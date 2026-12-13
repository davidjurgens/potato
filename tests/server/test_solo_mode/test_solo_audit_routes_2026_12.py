"""Solo mode routes changed in the December 2026 audit.

- POST /solo/api/optimize-prompt refuses with 400 when
  prompt_optimization.enabled is false (it ran anyway).
- A legacy refinement cycle's suggestions, queued for review, are approved
  and rejected over HTTP by the signed-in study owner.
- The edge-case check and revision routes answer.
"""
import json
import os
import shutil
import time
from datetime import datetime

import pytest
import requests
import yaml

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port


def _config(test_dir, port):
    data_dir = os.path.join(test_dir, "data")
    os.makedirs(data_dir, exist_ok=True)
    with open(os.path.join(data_dir, "items.json"), "w") as f:
        json.dump([{"id": f"a_{i:03d}", "text": f"Item {i}."} for i in range(10)], f)
    config = {
        'task_dir': '.',
        'port': port,
        'annotation_task_name': 'solo_audit_routes',
        'output_annotation_dir': 'annotations',
        'solo_mode': {
            'enabled': True,
            'labeling_models': [{'endpoint_type': 'ollama', 'model': 'test-dummy',
                                 'endpoint_url': 'http://127.0.0.1:1'}],
            'state_dir': 'solo_state',
            'prompt_optimization': {'enabled': False},
            'refinement_loop': {'enabled': True, 'trigger_interval': 1000,
                                'refinement_strategy': 'focused_edit',
                                'auto_apply_suggestions': False},
        },
        'data_files': ['data/items.json'],
        'item_properties': {'id_key': 'id', 'text_key': 'text'},
        'annotation_schemes': [{'name': 'sentiment', 'description': 'Classify',
                                'annotation_type': 'radio',
                                'labels': [{'name': 'positive'}, {'name': 'negative'}]}],
        'user_config': {'allow_no_password': True},
    }
    path = os.path.join(test_dir, "config.yaml")
    with open(path, "w") as f:
        yaml.dump(config, f)
    return path


@pytest.fixture(scope="module")
def server():
    tests_dir = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
    test_dir = os.path.join(tests_dir, "output", "solo_audit_routes")
    os.makedirs(test_dir, exist_ok=True)
    port = find_free_port(preferred_port=9372)
    srv = FlaskTestServer(port=port, debug=False, config_file=_config(test_dir, port))
    if not srv.start_server():
        pytest.skip("Could not start Flask server")
    srv._wait_for_server_ready(timeout=15)
    yield srv
    srv.stop_server()
    shutil.rmtree(test_dir, ignore_errors=True)


@pytest.fixture
def session(server):
    s = requests.Session()
    s.post(f"{server.base_url}/auth", data={"email": f"owner_{time.time()}", "pass": ""})
    yield s
    s.close()


def _manager():
    from potato.solo_mode.manager import get_solo_mode_manager
    return get_solo_mode_manager()


def _queue_legacy(mgr, suggestion):
    if mgr.current_prompt_version == 0:
        mgr.create_prompt_version('Classify sentiment.', 'user')
    mgr._pending_refinements.append({
        'kind': 'legacy_guidelines', 'cycle_number': 99, 'strategy': 'focused_edit',
        'suggestions': [suggestion], 'prompt_version_before': mgr.current_prompt_version,
        'created_at': datetime.now().isoformat()})
    return len(mgr._pending_refinements) - 1


def test_optimize_prompt_refuses_when_turned_off(server, session):
    r = session.post(f"{server.base_url}/solo/api/optimize-prompt", json={})
    assert r.status_code == 400
    assert 'enabled: false' in r.json()['error']


def test_pending_lists_a_queued_legacy_cycle(server, session):
    mgr = _manager()
    mgr._pending_refinements.clear()
    _queue_legacy(mgr, 'Sarcasm reads as negative.')
    r = session.get(f"{server.base_url}/solo/api/refinement/pending")
    assert r.status_code == 200
    item = r.json()['pending'][0]
    assert item['kind'] == 'legacy_guidelines'
    assert item['suggestions'] == ['Sarcasm reads as negative.']


def test_owner_approves_a_legacy_cycle_over_http(server, session):
    mgr = _manager()
    mgr._pending_refinements.clear()
    index = _queue_legacy(mgr, 'Hedged praise is neutral.')
    before = mgr.current_prompt_version
    r = session.post(f"{server.base_url}/solo/api/refinement/approve", json={'index': index})
    assert r.status_code == 200, r.text
    assert r.json()['new_prompt_version'] == before + 1
    assert 'Hedged praise is neutral.' in mgr.get_current_prompt_text()
    assert mgr.get_pending_refinements() == []


def test_owner_rejects_a_legacy_cycle_over_http(server, session):
    mgr = _manager()
    mgr._pending_refinements.clear()
    index = _queue_legacy(mgr, 'Never applied.')
    before = mgr.current_prompt_version
    r = session.post(f"{server.base_url}/solo/api/refinement/reject", json={'index': index})
    assert r.status_code == 200
    assert mgr.current_prompt_version == before
    assert 'Never applied.' not in mgr.get_current_prompt_text()


def test_edge_case_check_routes(server, session):
    r = session.get(f"{server.base_url}/solo/api/edge-cases/check")
    assert r.status_code == 200 and 'job' in r.json()
    # No labeled edge cases in this study: both actions say so.
    r = session.post(f"{server.base_url}/solo/api/edge-cases/check", json={})
    assert r.status_code == 400 and 'edge cases' in r.json()['error']
    r = session.post(f"{server.base_url}/solo/api/edge-cases/revise", json={})
    assert r.status_code == 400


def test_edge_case_routes_refuse_anonymous(server):
    assert requests.post(f"{server.base_url}/solo/api/edge-cases/check", json={}).status_code == 401
    assert requests.post(f"{server.base_url}/solo/api/edge-cases/revise", json={}).status_code == 401


def test_admin_key_without_a_session_reaches_the_route(server):
    """admin_required accepted the admin API key with no session; the
    owner-or-admin gate must too (a bad index then gets the route's 400)."""
    for action in ('approve', 'reject'):
        r = requests.post(f"{server.base_url}/solo/api/refinement/{action}",
                          json={'index': 999},
                          headers={'X-API-Key': server.admin_api_key})
        assert r.status_code == 400, (action, r.status_code, r.text)
        assert r.json()['error'] == 'Invalid index'


def test_a_moved_list_is_a_conflict(server, session):
    mgr = _manager()
    mgr._pending_refinements.clear()
    index = _queue_legacy(mgr, 'Should not apply.')
    before = mgr.current_prompt_version
    r = session.post(f"{server.base_url}/solo/api/refinement/approve",
                     json={'index': index, 'created_at': 'something-else'})
    assert r.status_code == 409
    assert mgr.current_prompt_version == before
    assert len(mgr.get_pending_refinements()) == 1
    mgr._pending_refinements.clear()
