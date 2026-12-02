"""`username` on submit_annotation is refused on every transport.

The SDK validates a tool call against the tool's published arguments and drops
names it does not list, so over /mcp and the `potato mcp connect` bridge a
`username` never reached the handler that refuses it: the write went to the
machine id and the call succeeded. The docs say the argument is refused, and
POST /api/mcp/tools/submit_annotation did refuse it.
"""

import asyncio
import os

import pytest
import yaml

pytest.importorskip("mcp.client.streamable_http")

from tests.helpers.flask_test_setup import FlaskTestServer  # noqa: E402
from tests.helpers.test_utils import TestConfigManager  # noqa: E402

SCHEMES = [{"annotation_type": "radio", "name": "x", "description": "y",
            "labels": ["a", "b"]}]


def _issue(config_file, **kwargs):
    from potato.server_utils.agent_tokens import issue_token

    with open(config_file) as f:
        config = yaml.safe_load(f)
    config["task_dir"] = os.path.dirname(os.path.abspath(config_file))
    return issue_token(kwargs.pop("name"), config=config, **kwargs)


def _call(server, token, name, args):
    """(is_error, text) for a tools/call over /mcp."""
    async def go():
        import httpx2
        from mcp.client import Client
        from mcp.client.streamable_http import streamable_http_client

        http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"},
                                  timeout=60)
        async with Client(streamable_http_client(f"{server.base_url}/mcp",
                                                 http_client=http), mode="auto") as c:
            try:
                r = await c.call_tool(name, args)
            except Exception as e:  # noqa: BLE001 - the refusal is the result
                return True, str(e)
            return r.is_error, "".join(getattr(b, "text", "") for b in r.content)
    return asyncio.run(go())


@pytest.fixture(scope="module")
def server():
    with TestConfigManager(
        "mcp_removed_arguments", SCHEMES, num_items=2,
        additional_config={
            "machine_annotators": {"enabled": True, "annotators": [
                {"id": "arg-bot", "kind": "llm"}]},
            "mcp": {"enabled": True, "allow_debug": True,
                    "tools": ["get_next_item", "submit_annotation"]},
        },
    ) as cfg:
        srv = FlaskTestServer(config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("server did not start")
        srv.token = _issue(cfg.config_path, name="bot", role="annotator",
                           machine_id="arg-bot")
        yield srv
        srv.stop()


def test_username_is_refused_over_mcp(server):
    is_error, text = _call(server, server.token, "potato__submit_annotation",
                           {"instance_id": "1", "answers": {"x": "a"},
                            "username": "alice"})
    assert is_error
    assert "no longer takes `username`" in text


def test_the_same_call_without_username_is_recorded(server):
    is_error, text = _call(server, server.token, "potato__submit_annotation",
                           {"instance_id": "1", "answers": {"x": "a"}})
    assert not is_error, text


def test_the_connect_bridge_refuses_it_too(server):
    """`potato mcp connect` builds its own server over the study's JSON
    routes; drive that server in-process."""
    from mcp.client import Client

    from potato.mcp_server.connect import build_connected_server

    bridge, _ = build_connected_server(server.base_url, server.token)

    async def go(args):
        async with Client(bridge) as c:
            try:
                r = await c.call_tool("potato__submit_annotation", args)
            except Exception as e:  # noqa: BLE001 - the refusal is the result
                return True, str(e)
            return r.is_error, "".join(getattr(b, "text", "") for b in r.content)

    is_error, text = asyncio.run(go({"instance_id": "2", "answers": {"x": "b"},
                                     "username": "alice"}))
    assert is_error
    assert "no longer takes `username`" in text
    is_error, text = asyncio.run(go({"instance_id": "2", "answers": {"x": "b"}}))
    assert not is_error, text
