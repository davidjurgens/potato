"""The trace analytics page on a phone: the per-model table scrolls in its own box
instead of pushing the page sideways."""

import pytest

pytest.importorskip("playwright.sync_api")

import requests  # noqa: E402

from potato_trace.run_tree import Run, build_payload  # noqa: E402
from tests.helpers.flask_test_setup import FlaskTestServer  # noqa: E402
from tests.helpers.mobile import PHONES, layout_problems, mobile_page  # noqa: E402
from tests.helpers.test_utils import TestConfigManager  # noqa: E402

KEY = "trace-key"


@pytest.fixture(scope="module")
def server():
    schemes = [{"annotation_type": "radio", "name": "ok",
                "description": "ok?", "labels": ["yes", "no"]}]
    extra = {
        "datasets": {"enabled": True, "storage": "file"},
        "trace_ingestion": {"enabled": True, "api_key": KEY, "notify_annotators": False},
        "analytics": {"pricing": {"gpt-4o": {"in": 0.0025, "out": 0.01}}},
    }
    with TestConfigManager("trace_analytics_ui", schemes, additional_config=extra,
                           admin_api_key="test-admin-api-key") as cfg:
        srv = FlaskTestServer(port=9977, config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("Failed to start server")
        # Long model names and big token counts make the table wider than a phone.
        for model in ("gpt-4o", "a-self-hosted-model-with-a-long-name", "another-unpriced-model"):
            run = Run("agent", "llm", status="success", latency=1.0, extra={
                "model": model, "prompt_tokens": 12_000_000, "completion_tokens": 3_000_000})
            r = requests.post(f"{srv.base_url}/api/traces/webhook",
                              json=build_payload([run], run.id, "p"), headers={"X-API-Key": KEY})
            assert r.status_code in (200, 201), r.text
        yield srv
        srv.stop()


@pytest.mark.parametrize("device", PHONES)
def test_fits_a_phone_and_the_table_scrolls_in_place(server, device):
    with mobile_page(device, server.base_url,
                     extra_headers={"X-API-Key": server.admin_api_key}) as page:
        page.goto(f"{server.base_url}/admin/eval/analytics?format=html")
        assert page.locator("table.ea-table td", has_text="another-unpriced-model").count() == 1
        assert not layout_problems(page)
        wrap = page.locator(".ea-table-wrap")
        scroll, client = wrap.evaluate("el => [el.scrollWidth, el.clientWidth]")
        assert scroll > client  # the table is wider than the phone, and scrolls here
