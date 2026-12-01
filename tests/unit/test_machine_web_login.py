"""Which declared machine ids may sign in through the web pages.

In a study with MCP on, an agent token is bound to the id, so a person signed
in under it shares the token's state: a person ticked the machine's consent in
the end-to-end run. Without MCP, machine pipelines post through the web routes
under their declared ids (tests/server/test_require_declaration_api.py), and
reserving the id broke them. `web_login` on the entry overrides either way.
"""

import pytest

from potato.annotator_origin import web_login_refused


def _config(mcp, web_login=None):
    entry = {"id": "bot", "kind": "tool"}
    if web_login is not None:
        entry["web_login"] = web_login
    config = {"machine_annotators": {"enabled": True, "annotators": [entry]}}
    if mcp:
        config["mcp"] = {"enabled": True}
    return config


@pytest.mark.parametrize("mcp, web_login, refused", [
    (True, None, True),
    (False, None, False),
    (True, True, False),
    (False, False, True),
])
def test_the_default_follows_mcp_and_the_entry_overrides_it(mcp, web_login, refused):
    assert web_login_refused(_config(mcp, web_login), "bot") is refused


@pytest.mark.parametrize("mcp", [True, False])
def test_a_person_is_never_refused(mcp):
    assert web_login_refused(_config(mcp), "alice") is False
    assert web_login_refused(_config(mcp), None) is False


def test_mcp_switched_off_does_not_reserve():
    config = _config(False)
    config["mcp"] = {"enabled": False}
    assert web_login_refused(config, "bot") is False


@pytest.mark.parametrize("variant", ["BOT", "Bot", " bot", "bot\t"])
def test_letter_case_and_spaces_do_not_get_around_it(variant):
    """On macOS and Windows "Bot" and "bot" are one annotation_output folder,
    so a person signed in as "Bot" shared the machine's state file."""
    assert web_login_refused(_config(True), variant) is True
