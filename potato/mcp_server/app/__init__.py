"""
The review app: an inline form in the chat client, for a person to confirm or
correct a machine annotator's proposed answer before it is recorded.

Served as an MCP App (`io.modelcontextprotocol/ui`): `potato__propose_annotation`
points at the `ui://` resource below, the host renders it in a sandboxed
iframe, and the form calls `potato__submit_annotation` through the host when
the person confirms or corrects.

The answer is recorded as the machine annotator's in both cases, flagged with
the review outcome. A person correcting a machine's proposal in a chat window
has not annotated the item under the study's protocol (no consent, no
training, no assignment), so the correction is not counted as a human
annotation. Clients without app support get the proposal as text, with a note
telling the model to ask the person in the conversation.

Only radio, select, likert, multiselect, number, slider and text are editable
in the form. Other schemes show the proposed value and point to Potato.
"""

from __future__ import annotations

import json
import os
from typing import Any, Callable

APP_URI = "ui://potato/review.html"

_FALLBACK = (
    "This client cannot show Potato's review form. Show the person the item "
    "and the proposed answers, ask them to confirm or correct them, then call "
    "potato__submit_annotation with the final answers and review "
    "{\"status\": \"confirmed\"} or {\"status\": \"corrected\"}."
)


def review_html() -> str:
    with open(os.path.join(os.path.dirname(__file__), "review.html"),
              encoding="utf-8") as f:
        return f.read()


def make_apps(propose_fn: Callable, propose_kwargs: dict):
    """An `Apps` extension carrying the review form and the tool that opens it."""
    from mcp.server.apps import Apps, ResourceCsp

    apps = Apps()
    # No network: the form is one file, and it reaches the study only through
    # the host's tools/call bridge.
    apps.add_html_resource(APP_URI, review_html(), name="potato-review",
                           title="Review an annotation",
                           csp=ResourceCsp(connect_domains=[], resource_domains=[]),
                           prefers_border=True)
    apps.tool(resource_uri=APP_URI, visibility=["model"], **propose_kwargs)(propose_fn)
    return apps


def with_fallback(call: Callable) -> Callable:
    """Wrap a propose call so clients without app support get instructions."""

    def wrapped(name: str, payload: dict, ctx: Any = None):
        text = call(name, payload, ctx)
        supported = False
        if ctx is not None:
            try:
                from mcp.server.apps import client_supports_apps

                supported = client_supports_apps(ctx)
            except Exception:  # noqa: BLE001
                supported = False
        if supported:
            return text
        try:
            body = json.loads(text)
        except (TypeError, ValueError):
            return text
        body["review_by_person"] = _FALLBACK
        return json.dumps(body, ensure_ascii=False, separators=(",", ":"))

    return wrapped


#: `_meta` for submit_annotation, so the form may call it through the host.
SUBMIT_META = {"ui": {"visibility": ["model", "app"]}}
