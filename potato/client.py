"""
A Python client for a running Potato server.

    from potato.client import PotatoClient

    # As a person, with a personal API token (api_tokens.enabled on the server)
    potato = PotatoClient("https://potato.example.org", token="potato_pat_...")

    # ...or by signing in, which keeps a session cookie
    potato = PotatoClient("http://localhost:8000")
    potato.login("alice", "secret")

    item = potato.current_item()
    potato.save(item["id"], labels={"sentiment": "positive"},
                spans=[{"schema": "entities", "name": "PER", "start": 0, "end": 5}])
    potato.next()

    # Admin calls take the admin key, or a token whose owner has an admin role
    admin = PotatoClient("http://localhost:8000", api_key="...")
    admin.export("jsonl")

Every method returns the server's parsed JSON. A refused request raises
PotatoError with the HTTP status and the server's message. The client is a
thin layer over the HTTP API in docs/api-reference/api_reference.md; the
full surface is in docs/api-reference/openapi.json.

(Not the same as potato.mcp_server.connect.PotatoClient, which is the MCP
bridge's internal client.)
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Union

import requests

__all__ = ["PotatoClient", "PotatoError"]


def _origin(url: str):
    """(scheme, host, port) with the scheme's default port filled in."""
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    scheme = (parts.scheme or "").lower()
    port = parts.port or {"http": 80, "https": 443}.get(scheme)
    return scheme, (parts.hostname or "").lower(), port


class PotatoError(RuntimeError):
    """A request the server refused. ``status`` is the HTTP status,
    ``body`` the parsed response when it was JSON."""

    def __init__(self, status: int, message: str, body: Any = None):
        super().__init__(f"{status}: {message}")
        self.status = status
        self.message = message
        self.body = body


LabelValue = Union[str, Iterable[str]]


class PotatoClient:
    """A session against one Potato server.

    Args:
        base_url: The server's address, including any path prefix
            (``https://host/study1``).
        token: A personal API token. Every request acts as its owner.
        api_key: The admin API key, for the admin endpoints.
        timeout: Seconds to wait for each response.
    """

    def __init__(self, base_url: str, *, token: Optional[str] = None,
                 api_key: Optional[str] = None, timeout: float = 30.0,
                 session: Optional[requests.Session] = None):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.http = session or requests.Session()
        if token:
            self.http.headers["Authorization"] = f"Bearer {token}"
        if api_key:
            self.http.headers["X-API-Key"] = api_key
        self._guard_redirects()

    def _guard_redirects(self) -> None:
        """Keep the credentials on this server. requests drops
        ``Authorization`` when a redirect changes host but forwards every
        other header, the admin key included; here both go whenever a
        redirect leaves the server's scheme, host and port."""
        base = _origin(self.base_url)
        rebuild = self.http.rebuild_auth

        def rebuild_auth(prepared, response):
            rebuild(prepared, response)
            if _origin(prepared.url) != base:
                prepared.headers.pop("Authorization", None)
                prepared.headers.pop("X-API-Key", None)
        self.http.rebuild_auth = rebuild_auth

    # ------------------------------------------------------------ plumbing

    def request(self, method: str, path: str, *, params: Optional[dict] = None,
                json: Any = None, data: Optional[dict] = None,
                allow_redirects: bool = True) -> Any:
        """Send a request to ``path`` (starting with ``/``) and return the
        parsed JSON, or the text for a non-JSON answer."""
        response = self.http.request(method, self.base_url + path, params=params,
                                     json=json, data=data, timeout=self.timeout,
                                     allow_redirects=allow_redirects)
        try:
            body = response.json()
        except ValueError:
            body = None
        if response.status_code >= 400:
            message = ""
            if isinstance(body, dict):
                message = body.get("error") or body.get("message") or ""
            raise PotatoError(response.status_code, message or response.reason, body)
        return body if body is not None else response.text

    def get(self, path: str, **params) -> Any:
        return self.request("GET", path, params={k: v for k, v in params.items()
                                                  if v is not None})

    def post(self, path: str, json: Any = None) -> Any:
        return self.request("POST", path, json=json)

    # ------------------------------------------------------------ accounts

    def register(self, username: str, password: str = "") -> None:
        """Create an account (where the project lets anyone register)."""
        self.request("POST", "/register", data={"email": username, "pass": password})

    def login(self, username: str, password: str = "") -> Dict[str, Any]:
        """Sign in and keep the session cookie. Raises PotatoError when the
        server did not sign you in."""
        self.request("POST", "/auth", data={"email": username, "pass": password})
        try:
            return self.current_item()
        except PotatoError as exc:
            if exc.status == 401:
                raise PotatoError(401, f"Signing in as {username!r} failed") from exc
            raise

    # ---------------------------------------------------------- annotating

    def current_item(self) -> Dict[str, Any]:
        """The item you are on: ``id``, ``current_index``, ``data`` and more."""
        body = self.get("/api/current_instance")
        if isinstance(body, dict) and "id" not in body:
            data = body.get("data") or {}
            body["id"] = data.get("id") or body.get("instance_id")
        return body

    def annotations(self, instance_id: str) -> Dict[str, Any]:
        """Your stored labels and spans on one item."""
        return self.get("/get_annotations", instance_id=instance_id)

    def save(self, instance_id: str, labels: Optional[Dict[str, LabelValue]] = None,
             spans: Optional[List[Dict[str, Any]]] = None,
             raw: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """Save annotations on one item, as the annotation page does.

        Args:
            labels: ``{scheme: label}`` for a single choice, ``{scheme:
                [labels]}`` for a multiselect (the list is the whole answer),
                or ``{scheme: "text"}`` for a text box (pass it in ``raw``
                as ``{"scheme:::text_box": "..."}`` instead when the scheme
                is free text).
            spans: ``{"schema", "name", "start", "end"}`` dicts; ``start``
                and ``end`` are character offsets into the item's text,
                ``end`` exclusive. Spans are added; to remove one, pass it
                with ``"value": None``.
            raw: Extra ``"scheme:::label": value`` entries, sent as given.
        """
        annotations: Dict[str, str] = {}
        cleared: List[str] = []
        for scheme, value in (labels or {}).items():
            if isinstance(value, str):
                annotations[f"{scheme}:::{value}"] = value
            else:
                values = list(value)
                if not values:
                    cleared.append(scheme)
                for v in values:
                    annotations[f"{scheme}:::{v}"] = str(v)
        annotations.update(raw or {})
        span_list = []
        for span in spans or []:
            entry = {"title": span.get("name"), "target_field": "", **span}
            entry.setdefault("value", span.get("name"))
            span_list.append(entry)
        payload: Dict[str, Any] = {"instance_id": instance_id, "annotations": annotations,
                                   "span_annotations": span_list}
        if cleared:
            payload["cleared_schemas"] = cleared
        return self.post("/updateinstance", payload)

    def _navigate(self, body: dict) -> Dict[str, Any]:
        self.request("POST", "/annotate", json=body, allow_redirects=False)
        return self.current_item()

    def next(self) -> Dict[str, Any]:
        """Move to the next item and return it."""
        return self._navigate({"action": "next_instance"})

    def previous(self) -> Dict[str, Any]:
        """Move to the previous item and return it."""
        return self._navigate({"action": "prev_instance"})

    def go_to(self, index: int) -> Dict[str, Any]:
        """Move to the item at ``index`` in your queue and return it."""
        return self._navigate({"action": "go_to", "go_to": int(index)})

    # ------------------------------------------------- qualitative coding

    def coded_segments(self, code: Optional[str] = None, **filters) -> Dict[str, Any]:
        """Passages coded with ``code`` (``scheme::name``); filters as in
        GET /api/codebook/segments (coder, case, attribute, value, limit,
        offset)."""
        return self.get("/api/codebook/segments", code=code, **filters)

    def keyword_in_context(self, query: str, limit: int = 200) -> Dict[str, Any]:
        return self.get("/api/codebook/kwic", q=query, limit=limit)

    def word_frequency(self, code: Optional[str] = None, **params) -> Dict[str, Any]:
        return self.get("/api/codebook/words", code=code, **params)

    # --------------------------------------------------------------- admin

    def overview(self) -> Dict[str, Any]:
        """Admin: the dashboard overview (progress, users, items)."""
        return self.get("/admin/api/overview")

    def items(self, page: int = 1, page_size: int = 100, **params) -> Dict[str, Any]:
        """Admin: one page of the instances table."""
        return self.get("/admin/api/instances", page=page, page_size=page_size, **params)

    def export(self, fmt: str, output: Optional[str] = None,
               options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Admin: run an export on the server. Files are written under the
        study's exports folder; the answer lists them."""
        body: Dict[str, Any] = {"format": fmt}
        if output:
            body["output"] = output
        if options:
            body["options"] = options
        return self.post("/admin/api/export", body)

    def code_agreement(self, schema: Optional[str] = None,
                       coders: Optional[List[str]] = None) -> Dict[str, Any]:
        """Admin: intercoder agreement per code."""
        return self.request("GET", "/admin/api/code_agreement",
                            params={"schema": schema, "coder": coders or None})

    def audit_log(self, limit: int = 200, actor: Optional[str] = None) -> Dict[str, Any]:
        """Admin: the newest admin actions."""
        return self.get("/admin/api/audit_log", limit=limit, actor=actor)
