"""
POST /admin/api/config changes assignment on the running server.

The item and user managers read the per-item cap, the per-user cap and the
assignment strategy once at startup, and the route wrote only the config
dict: the dashboard showed the new values while assignment kept the old
ones until a restart. Unknown keys were answered "success" and ignored.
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
ITEMS = [{"id": f"i{n}", "text": f"Item {n}"} for n in range(6)]


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("admin_config_live")
    data_file = create_test_data_file(test_dir, ITEMS)
    config_file = create_test_config(
        test_dir, SCHEMES, data_files=[data_file], require_password=False,
        additional_config={"assignment_strategy": "fixed_order",
                           "max_annotations_per_user": 5,
                           "num_annotators_per_item": 3})
    srv = FlaskTestServer(config_file=config_file, debug=False)
    if not srv.start():
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _admin(server):
    return {"X-API-Key": server.admin_api_key}


def _post(server, body):
    return requests.post(f"{server.base_url}/admin/api/config", json=body,
                         headers=_admin(server))


def _login(server, user):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{server.base_url}/annotate")
    return s


def test_get_reports_what_assignment_uses(server):
    body = requests.get(f"{server.base_url}/admin/api/config", headers=_admin(server)).json()
    # The cap came from num_annotators_per_item; config's
    # max_annotations_per_item was never set and used to show -1.
    assert body["max_annotations_per_item"] == 3
    assert body["assignment_strategy"] == "fixed_order"
    assert "random" in body["switchable_strategies"]


def test_unknown_keys_are_refused_and_nothing_is_applied(server):
    from potato.item_state_management import get_item_state_manager
    before = get_item_state_manager().max_annotations_per_item
    r = _post(server, {"max_annotations_per_item": 9, "max_anotations_per_user": 2})
    assert r.status_code == 400 and "max_anotations_per_user" in r.json()["error"]
    assert get_item_state_manager().max_annotations_per_item == before


def test_the_item_cap_reaches_the_item_manager(server):
    from potato.item_state_management import get_item_state_manager
    r = _post(server, {"max_annotations_per_item": 2})
    assert r.status_code == 200, r.text
    assert get_item_state_manager().max_annotations_per_item == 2
    assert r.json()["config"]["max_annotations_per_item"] == 2


def test_the_strategy_reaches_the_item_manager(server):
    from potato.item_state_management import AssignmentStrategy, get_item_state_manager
    r = _post(server, {"assignment_strategy": "random"})
    assert r.status_code == 200, r.text
    assert get_item_state_manager().assignment_strategy == AssignmentStrategy.RANDOM
    assert _post(server, {"assignment_strategy": "fixed_order"}).status_code == 200
    assert get_item_state_manager().assignment_strategy == AssignmentStrategy.FIXED_ORDER


def test_a_strategy_built_at_startup_needs_a_restart(server):
    from potato.item_state_management import AssignmentStrategy, get_item_state_manager
    r = _post(server, {"assignment_strategy": "active_learning"})
    assert r.status_code == 409 and "restart" in r.json()["error"]
    assert get_item_state_manager().assignment_strategy == AssignmentStrategy.FIXED_ORDER


def test_the_user_cap_reaches_existing_and_new_annotators(server):
    from potato.user_state_management import get_user_state_manager
    _login(server, "early")
    usm = get_user_state_manager()
    assert usm.get_user_state("early").get_max_assignments() == 5
    r = _post(server, {"max_annotations_per_user": 2})
    assert r.status_code == 200, r.text
    assert usm.get_max_annotations_per_user() == 2
    assert usm.get_user_state("early").get_max_assignments() == 2
    _login(server, "late")
    assert usm.get_user_state("late").get_max_assignments() == 2


def test_a_limit_set_for_one_annotator_is_kept(server):
    from potato.user_state_management import get_user_state_manager
    _login(server, "special")
    usm = get_user_state_manager()
    usm.get_user_state("special").set_max_assignments(4)
    assert _post(server, {"max_annotations_per_user": 3}).status_code == 200
    assert usm.get_user_state("special").get_max_assignments() == 4


@pytest.mark.parametrize("value", ["5", -2, True, 1.5])
def test_bad_numbers_are_refused(server, value):
    assert _post(server, {"max_annotations_per_item": value}).status_code == 400


def test_the_cap_is_written_where_the_config_set_it(server):
    from potato.server_utils.config_module import config
    assert _post(server, {"max_annotations_per_item": 4}).status_code == 200
    assert config["num_annotators_per_item"] == 4
    assert "max_annotations_per_item" not in config


def test_zero_means_no_limit_for_both_caps(server):
    from potato.item_state_management import get_item_state_manager
    from potato.user_state_management import get_user_state_manager
    r = _post(server, {"max_annotations_per_user": 0, "max_annotations_per_item": 0})
    assert r.status_code == 200, r.text
    assert get_user_state_manager().get_max_annotations_per_user() == -1
    assert get_item_state_manager().max_annotations_per_item == -1


@pytest.fixture(scope="module")
def mapping_server():
    test_dir = create_test_directory("admin_config_live_mapping")
    data_file = create_test_data_file(test_dir, ITEMS)
    config_file = create_test_config(
        test_dir, SCHEMES, data_files=[data_file], require_password=False,
        additional_config={"assignment_strategy": "fixed_order",
                           "num_annotators_per_item": {"default": 3, "min": 2}})
    srv = FlaskTestServer(config_file=config_file, debug=False)
    if not srv.start():
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def test_the_mapping_form_takes_the_new_default(mapping_server):
    """The form sends every field. With `num_annotators_per_item` as a
    mapping, any save used to be refused (potato-skill F2 review)."""
    from potato.item_state_management import get_item_state_manager
    from potato.server_utils.config_module import config
    server = mapping_server
    r = _post(server, {"max_annotations_per_item": 3, "assignment_strategy": "random"})
    assert r.status_code == 200, r.text
    assert _post(server, {"max_annotations_per_item": 4}).status_code == 200
    assert config["num_annotators_per_item"] == {"default": 4, "min": 2}
    assert get_item_state_manager().max_annotations_per_item == 4
