"""The authoring tools on a study's /mcp: granted, gated, and sealed.

`validate_config` runs inside the study server, whose environment holds its
admin key. These drive the real endpoint with the SDK client: a ${VAR} sent
to it comes back as written, a credential issued for one tool cannot call
another, and an authoring tool mcp.tools leaves out is not served at all.
"""

import asyncio
import json
import os

import pytest
import yaml

pytest.importorskip("mcp.client.streamable_http")

from tests.helpers.flask_test_setup import FlaskTestServer  # noqa: E402
from tests.helpers.test_utils import TestConfigManager  # noqa: E402

SECRET = "authoring-gate-secret-51c2"
SCHEMES = [{"annotation_type": "radio", "name": "x", "description": "y",
            "labels": ["a", "b"]}]
PROBE = """annotation_task_name: t
output_annotation_dir: out
data_files: [x.json]
item_properties: {id_key: id, text_key: text}
alert_time_each_instance: "${AUTHORING_GATE_PROBE}"
annotation_schemes:
  - {annotation_type: radio, name: x, description: y, labels: [a, b]}
"""


def _issue(config_file, **kwargs):
    from potato.server_utils.agent_tokens import issue_token

    with open(config_file) as f:
        config = yaml.safe_load(f)
    config["task_dir"] = os.path.dirname(os.path.abspath(config_file))
    return issue_token(kwargs.pop("name"), config=config, **kwargs)


async def _session(url, token, work):
    import httpx2
    from mcp.client import Client
    from mcp.client.streamable_http import streamable_http_client

    http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60)
    async with Client(streamable_http_client(url, http_client=http), mode="auto") as c:
        return await work(c)


def _tools(server, token):
    async def work(c):
        return sorted(t.name for t in (await c.list_tools()).tools)
    return asyncio.run(_session(f"{server.base_url}/mcp", token, work))


def _call(server, token, name, args):
    """(is_error, text) for a tools/call; a JSON-RPC refusal comes back as text."""
    async def work(c):
        try:
            r = await c.call_tool(name, args)
        except Exception as e:  # noqa: BLE001 - the refusal is the result
            return True, str(e)
        return r.is_error, "".join(getattr(b, "text", "") for b in r.content)
    return asyncio.run(_session(f"{server.base_url}/mcp", token, work))


@pytest.fixture(scope="module")
def server():
    os.environ["AUTHORING_GATE_PROBE"] = SECRET
    with TestConfigManager(
        "mcp_authoring_gate", SCHEMES, num_items=2,
        additional_config={
            "admin_api_key": "authoring-gate-admin",
            # propose_annotation, and so the review form, is listed only to a
            # credential with a machine of its own.
            "machine_annotators": {"enabled": True, "annotators": [
                {"id": "gate-bot", "kind": "llm"}]},
            "mcp": {"enabled": True, "allow_debug": True,
                    "tools": ["get_task_spec", "validate_config", "list_examples",
                              "propose_annotation"],
                    "audit_log": "mcp_audit.jsonl"},
        },
    ) as cfg:
        srv = FlaskTestServer(port=9749, config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("server did not start")
        srv.open_token = _issue(cfg.config_path, name="author", role="annotator",
                                machine_id="gate-bot")
        srv.narrow_token = _issue(cfg.config_path, name="narrow", role="annotator",
                                  tools=["get_task_spec"])
        srv.audit_path = os.path.join(os.path.dirname(cfg.config_path), "mcp_audit.jsonl")
        yield srv
        srv.stop()
    os.environ.pop("AUTHORING_GATE_PROBE", None)


class TestTheGate:
    def test_only_granted_authoring_tools_are_served(self, server):
        tools = _tools(server, server.open_token)
        assert "potato__validate_config" in tools
        assert "potato__list_examples" in tools
        # In the SDK's authoring set, but not in mcp.tools here.
        assert "potato__list_plugins" not in tools
        assert "potato__get_config_schema" not in tools

    def test_a_narrow_token_sees_only_its_tool(self, server):
        assert _tools(server, server.narrow_token) == ["potato__get_task_spec"]

    def test_a_narrow_token_cannot_call_an_authoring_tool(self, server):
        is_error, text = _call(server, server.narrow_token,
                               "potato__validate_config", {"yaml_text": PROBE})
        assert is_error
        assert "issued without 'validate_config'" in text
        assert SECRET not in text
        events = [json.loads(line) for line in open(server.audit_path)]
        assert any(e["event"] == "not_granted_to_token"
                   and e["tool"] == "validate_config" and e["agent"] == "narrow"
                   for e in events)

    def test_an_ungranted_authoring_tool_cannot_be_called(self, server):
        is_error, text = _call(server, server.open_token,
                               "potato__list_plugins", {})
        assert is_error


class TestTheSeal:
    def test_a_var_reference_comes_back_as_written(self, server):
        is_error, text = _call(server, server.open_token,
                               "potato__validate_config", {"yaml_text": PROBE})
        assert not is_error
        assert SECRET not in text
        assert "${AUTHORING_GATE_PROBE}" in text

    def test_the_admin_key_does_not_come_back(self, server):
        os.environ["POTATO_ADMIN_API_KEY"] = "gate-env-admin-key-90df"
        try:
            text = _call(server, server.open_token, "potato__validate_config",
                         {"yaml_text": PROBE.replace("AUTHORING_GATE_PROBE",
                                                     "POTATO_ADMIN_API_KEY")})[1]
        finally:
            os.environ.pop("POTATO_ADMIN_API_KEY", None)
        assert "gate-env-admin-key-90df" not in text


class TestNoStreams:
    @pytest.mark.parametrize("method", ["GET", "DELETE", "PUT"])
    def test_only_post_is_answered(self, server, method):
        import requests

        r = requests.request(method, f"{server.base_url}/mcp", timeout=5,
                             headers={"Authorization": f"Bearer {server.open_token}",
                                      "Accept": "text/event-stream"})
        assert r.status_code == 405
        assert r.headers["Allow"] == "POST"

    def test_without_a_credential_it_is_still_401(self, server):
        import requests

        assert requests.get(f"{server.base_url}/mcp", timeout=5).status_code == 401


class TestTheReviewForm:
    def _resources(self, server, token):
        async def work(c):
            return sorted(str(r.uri) for r in (await c.list_resources()).resources)
        return asyncio.run(_session(f"{server.base_url}/mcp", token, work))

    def test_it_is_listed_only_with_propose_annotation(self, server):
        assert any(u.startswith("ui://") for u in self._resources(server, server.open_token))
        narrow = self._resources(server, server.narrow_token)
        assert narrow and not any(u.startswith("ui://") for u in narrow)

    def test_it_cannot_be_read_without_propose_annotation(self, server):
        uri = next(u for u in self._resources(server, server.open_token)
                   if u.startswith("ui://"))

        async def read(c):
            try:
                await c.read_resource(uri)
            except Exception as e:  # noqa: BLE001 - the refusal is the result
                return str(e)
            return "read"
        assert asyncio.run(_session(f"{server.base_url}/mcp", server.open_token, read)) == "read"
        refused = asyncio.run(_session(f"{server.base_url}/mcp", server.narrow_token, read))
        assert "propose_annotation" in refused
