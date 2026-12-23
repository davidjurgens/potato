"""Item fields that name files: what the server reads for display.

A trace posted to /api/traces/webhook becomes an item carrying every key its
sender supplied. A `code` field whose value looked like a path used to be read
from the server's disk and shown to the annotator, so a trace producer could
publish user_config.json, the project YAML or (through a transcript field)
admin_api_key.txt. Values on such items are now text. Admin data still reads
files, but only inside task_dir / media_directory and never server files.
"""

import json
import os
import time

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)

PROBE = "PROBE_CONTENT_7f3a91"          # inside a project file admin data may show
SECRET = "trace-file-read-secret-55c2"  # only in the config file


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("trace_item_file_reads")
    with open(os.path.join(test_dir, "probe.yaml"), "w") as f:
        f.write(f"probe: {PROBE}\n")
    port = find_free_port()
    # FlaskTestServer runs from a copy of the config with this name (it runs
    # in this process); that copy is the config file the server loaded.
    active_config = f"test_config_port_{port}_{os.getpid()}.yaml"
    rows = [
        {"id": "admin_ok", "text": "admin item", "patch": "probe.yaml"},
        {"id": "admin_config", "text": "admin item", "patch": active_config},
    ]
    data_file = create_test_data_file(test_dir, rows)
    config_file = create_test_config(
        test_dir,
        [{"annotation_type": "radio", "name": "q", "description": "Quality",
          "labels": ["good", "bad"]}],
        data_files=[data_file],
        secret_key=SECRET,
        additional_config={
            "trace_ingestion": {"enabled": True, "api_key": "",
                                "allow_unauthenticated": True},
            "instance_display": {"fields": [
                {"key": "text", "type": "text"},
                {"key": "patch", "type": "code"},
            ]},
        },
    )
    assert os.path.basename(config_file) == "config.yaml", config_file
    srv = FlaskTestServer(port=port, config_file=config_file)
    if not srv.start():
        pytest.fail("Failed to start server")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _pages_by_instance(base_url):
    """Log a fresh annotator in and return {instance_id: annotation page html}."""
    s = requests.Session()
    s.post(f"{base_url}/register", data={"email": "reader", "pass": "x", "action": "signup"})
    s.post(f"{base_url}/auth", data={"email": "reader", "pass": "x", "action": "login"})
    pages = {}
    for _ in range(10):
        html = s.get(f"{base_url}/annotate").text
        iid = s.get(f"{base_url}/api/current_instance").json().get("instance_id")
        if not iid or iid in pages:
            break
        pages[iid] = html
        s.post(f"{base_url}/updateinstance",
               json={"instance_id": iid, "annotations": {"q:::good": "true"}})
        time.sleep(0.2)
        s.post(f"{base_url}/annotate", json={"action": "next_instance"})
    return pages


def test_trace_values_are_text_and_admin_reads_stay_in_the_project(server):
    # The report's payload, plus a path to a file admin data may show.
    for trace_id, patch in (("t_config", "config.yaml"), ("t_probe", "probe.yaml")):
        r = requests.post(f"{server.base_url}/api/traces/webhook",
                          json={"id": trace_id, "task_description": "review",
                                "patch": patch, "_potato_untrusted_source": ""})
        assert r.status_code in (200, 201), r.text
    time.sleep(0.5)

    pages = _pages_by_instance(server.base_url)
    assert {"webhook_t_config", "webhook_t_probe", "admin_ok", "admin_config"} <= set(pages), \
        sorted(pages)

    # Trace items: neither file is read, even the one admin data may show.
    for iid in ("webhook_t_config", "webhook_t_probe"):
        assert SECRET not in pages[iid], f"{iid} shows the config file"
        assert PROBE not in pages[iid], f"{iid} read a file named by an outside sender"
    assert "config.yaml" in pages["webhook_t_config"]      # shown as the text it is

    # Admin data: a project file is still read; the config file is not.
    assert PROBE in pages["admin_ok"]
    assert SECRET not in pages["admin_config"]
