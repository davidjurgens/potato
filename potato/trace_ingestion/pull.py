"""
Pull traces from Arize Phoenix or Pydantic Logfire on request.

The webhook and OTLP routes take traces a service pushes. These fetch a time
window of spans from a service that keeps them, convert them with the
platform converters, and add each trace as an item, like any ingested trace.

Where to fetch from and the credentials come only from the config
(``trace_ingestion.pull``), never from a request:

.. code-block:: yaml

    trace_ingestion:
      enabled: true
      pull:
        phoenix: {url: "http://phoenix.internal:6006", api_key_env: PHOENIX_API_KEY}
        logfire: {url: "https://logfire-us.pydantic.dev", token_env: LOGFIRE_READ_TOKEN}

- **phoenix**: ``GET /v1/projects/<project>/spans`` with ``start_time`` and
  ``end_time``, following ``next_cursor``.
- **logfire**: ``POST /v2/query`` over the ``records`` table, spans only,
  bounded by ``min_timestamp`` / ``max_timestamp``.

Phoenix stops at ``MAX_SPANS`` spans and Logfire at ``LOGFIRE_MAX_ROWS``
(the most its query API returns); both say when they did.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

MAX_SPANS = 20000
#: Logfire's query API returns 100 rows unless the body sets `limit`, and
#: allows at most 10,000 (pydantic.dev/docs/logfire/manage/query-api/).
#: Without `limit` a pull stopped at 100 spans and still looked whole.
LOGFIRE_MAX_ROWS = 10000
PAGE = 1000
TIMEOUT = 30
SOURCES = ("phoenix", "logfire")

LOGFIRE_SQL = (
    "SELECT trace_id, span_id, parent_span_id, span_name, message, start_timestamp, "
    "end_timestamp, kind, attributes, is_exception, exception_message "
    "FROM records WHERE kind = 'span' ORDER BY start_timestamp LIMIT {limit}"
)


class PullProblem(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def settings(config: Dict[str, Any], source: str) -> Dict[str, Any]:
    if source not in SOURCES:
        raise PullProblem(f"source must be one of {', '.join(SOURCES)}")
    block = ((config.get("trace_ingestion") or {}).get("pull") or {}).get(source)
    if not isinstance(block, dict) or not block.get("url"):
        raise PullProblem(f"trace_ingestion.pull.{source}.url is not configured")
    url = str(block["url"]).rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise PullProblem(f"trace_ingestion.pull.{source}.url must be http(s)")
    env = block.get("api_key_env" if source == "phoenix" else "token_env") or (
        "PHOENIX_API_KEY" if source == "phoenix" else "LOGFIRE_READ_TOKEN")
    return {"url": url, "token": os.environ.get(str(env)) or ""}


def _get(session, method: str, url: str, token: str, **kw):
    import requests
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        response = session.request(method, url, headers=headers, timeout=TIMEOUT,
                                   allow_redirects=False, **kw)
    except requests.RequestException as exc:
        raise PullProblem(f"could not reach the service: {type(exc).__name__}", 502)
    if response.status_code in (401, 403):
        raise PullProblem("the service refused the credentials", 502)
    if not 200 <= response.status_code < 300:
        raise PullProblem(f"the service answered HTTP {response.status_code}", 502)
    try:
        return response.json()
    except ValueError:
        raise PullProblem("the service's answer was not JSON", 502)


def pull_phoenix(config: Dict[str, Any], project: str, start_time: Optional[str] = None,
                 end_time: Optional[str] = None, session=None) -> Tuple[List[Dict[str, Any]], bool]:
    """``(spans, cut_short)`` for a Phoenix project and time window."""
    import requests
    from urllib.parse import quote
    if not isinstance(project, str) or not project.strip():
        raise PullProblem("project must name a Phoenix project")
    cfg = settings(config, "phoenix")
    session = session or requests.Session()
    url = f"{cfg['url']}/v1/projects/{quote(project.strip(), safe='')}/spans"
    spans: List[Dict[str, Any]] = []
    cursor = None
    seen_cursors = set()
    # A cursor that does not move (a proxy serving a cached page, a project
    # being deleted) must not hold the request forever.
    for _page in range(MAX_SPANS // PAGE + 5):
        params = {"limit": PAGE}
        if start_time:
            params["start_time"] = start_time
        if end_time:
            params["end_time"] = end_time
        if cursor:
            params["cursor"] = cursor
        page = _get(session, "GET", url, cfg["token"], params=params)
        rows = page.get("data") or [] if isinstance(page, dict) else []
        spans.extend(rows)
        cursor = page.get("next_cursor") if isinstance(page, dict) else None
        if len(spans) >= MAX_SPANS:
            return spans[:MAX_SPANS], True
        if not cursor:
            return spans, False
        if not rows or cursor in seen_cursors:
            return spans, True  # a cursor that leads nowhere new
        seen_cursors.add(cursor)
    return spans, True


def pull_logfire(config: Dict[str, Any], start_time: Optional[str] = None,
                 end_time: Optional[str] = None, session=None) -> Tuple[List[Dict[str, Any]], bool]:
    """``(rows, cut_short)`` of spans in a Logfire time window."""
    import requests
    cfg = settings(config, "logfire")
    session = session or requests.Session()
    # Logfire requires min_timestamp; sent without one the request is not a
    # documented query, so it is refused here with a reason.
    if not start_time:
        raise PullProblem("a Logfire pull needs start_time: Logfire's query API "
                          "requires min_timestamp")
    body: Dict[str, Any] = {"sql": LOGFIRE_SQL.format(limit=LOGFIRE_MAX_ROWS),
                            "limit": LOGFIRE_MAX_ROWS, "min_timestamp": start_time}
    if end_time:
        body["max_timestamp"] = end_time
    data = _get(session, "POST", f"{cfg['url']}/v2/query", cfg["token"], json=body)
    from potato.trace_converter.converters.platform_converters import LogfireConverter
    rows = LogfireConverter._rows(data)
    # A full page means there may be more: the window was cut short.
    return rows[:LOGFIRE_MAX_ROWS], len(rows) >= LOGFIRE_MAX_ROWS


def _fields(source: str, span: Dict[str, Any]) -> Tuple[str, str, str, int]:
    """``(trace id, span id, parent id, end ns)`` of a pulled span."""
    from potato.trace_converter.converters.platform_converters import _nanos
    if source == "phoenix":
        context = span.get("context") or {}
        return (str(context.get("trace_id") or span.get("trace_id") or ""),
                str(context.get("span_id") or span.get("span_id") or ""),
                str(span.get("parent_id") or span.get("parent_span_id") or ""),
                _nanos(span.get("end_time") or span.get("end_time_unix_nano")))
    return (str(span.get("trace_id") or ""), str(span.get("span_id") or ""),
            str(span.get("parent_span_id") or ""), _nanos(span.get("end_timestamp")))


def complete_traces(source: str, spans: List[Dict[str, Any]], end_time: Optional[str],
                    cut_short: bool) -> Tuple[List[Dict[str, Any]], List[str]]:
    """The spans of the traces that arrived whole, and the ids of those that
    did not. A trace is partial when one of its spans names a parent that is
    not there (it began before the window), when it has no root, when its
    root ends after the window (its later spans are past the edge), or, after
    a cut, when it holds the last span fetched. A partial trace is left out,
    so that a pull over a wider window adds it whole."""
    from potato.trace_converter.converters.platform_converters import _nanos
    by_trace: Dict[str, List[Tuple[Dict[str, Any], Tuple[str, str, str, int]]]] = {}
    for span in spans:
        fields = _fields(source, span)
        by_trace.setdefault(fields[0], []).append((span, fields))
    edge = _nanos(end_time) if end_time else 0
    last = _fields(source, spans[-1])[0] if cut_short and spans else None
    whole, partial = [], []
    for trace_id, members in by_trace.items():
        ids = {f[1] for _, f in members}
        roots = [f for _, f in members if not f[2]]
        orphan = any(f[2] and f[2] not in ids for _, f in members)
        late = bool(edge) and any(f[3] > edge for f in roots)
        if orphan or not roots or late or trace_id == last:
            partial.append(trace_id)
        else:
            whole.extend(span for span, _ in members)
    return whole, partial


def pull(config: Dict[str, Any], source: str, *, project: str = "", start_time: Optional[str] = None,
         end_time: Optional[str] = None, session=None) -> Dict[str, Any]:
    """Fetch and convert. Returns ``{traces, spans, cut_short, partial}`` with
    each whole trace as the item it becomes (``metadata.source`` the service,
    ``metadata.original_id`` its trace id, ``metadata.pull_window``), and the
    ids of the traces left out because they crossed the window."""
    from potato.trace_converter.registry import converter_registry
    if source == "phoenix":
        spans, cut = pull_phoenix(config, project, start_time, end_time, session)
    else:
        settings(config, source)
        spans, cut = pull_logfire(config, start_time, end_time, session)
    whole, partial = complete_traces(source, spans, end_time, cut)
    traces = converter_registry.convert(source, whole) if whole else []
    items = []
    for trace in traces:
        item = trace.to_dict()
        original = str(item["id"])
        item["id"] = f"{source}_{original}"
        meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        item["metadata"] = {**meta, "source": source, "original_id": original,
                            "pull_window": {"start": start_time, "end": end_time}}
        items.append(item)
    return {"traces": items, "spans": len(spans), "cut_short": cut, "partial": partial}
