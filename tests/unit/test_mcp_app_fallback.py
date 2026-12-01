"""What propose_annotation tells the model about the review form.

Over stateless HTTP, a client on the older `initialize` handshake states its
capabilities in a request no later call can see. The server read that as "no
app support" and told the model to ask in chat, while the client may have
been showing the form. Unknown now gets a note that covers both cases.
"""

import json
from types import SimpleNamespace

import pytest

pytest.importorskip("mcp.server.apps")

from mcp.types import ClientCapabilities  # noqa: E402

from potato.mcp_server.app import _MAYBE, apps_support, with_fallback  # noqa: E402

PROPOSAL = json.dumps({"instance_id": "i1", "answers": {"s": "a"}})


def _ctx(caps):
    return SimpleNamespace(session=SimpleNamespace(client_capabilities=caps))


APPS = ClientCapabilities(extensions={"io.modelcontextprotocol/ui": {
    "mimeTypes": ["text/html;profile=mcp-app"]}})
NO_APPS = ClientCapabilities()


@pytest.mark.parametrize("ctx, expected", [
    (_ctx(APPS), True),
    (_ctx(NO_APPS), False),
    (_ctx(None), None),
    (None, None),
])
def test_support_is_three_way(ctx, expected):
    assert apps_support(ctx) is expected


def _shown(ctx):
    return with_fallback(lambda name, payload, ctx: PROPOSAL)("propose", {}, ctx)


def test_an_apps_client_gets_the_proposal_alone():
    assert "review_by_person" not in json.loads(_shown(_ctx(APPS)))


def test_a_client_that_declares_no_apps_still_gets_the_conditional_note():
    """The ext-apps basic-host renders the form and declares capabilities {}.
    A definite "this client cannot show the form" contradicted the screen."""
    note = json.loads(_shown(_ctx(NO_APPS)))["review_by_person"]
    assert note == _MAYBE


def test_an_unknown_client_gets_the_note_for_both_cases():
    note = json.loads(_shown(_ctx(None)))["review_by_person"]
    assert note == _MAYBE
    assert "If the person can see Potato's review form" in note
