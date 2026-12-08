"""
MCP Agent Proxy

Talks to an agent exposed as a tool on an MCP server: each message is one
``tools/call`` of the configured tool, inside one MCP session per
conversation, so a multi-turn exchange keeps whatever state the server holds
for the session.

Configuration (``agent_proxy`` or an experiment agent under
``datasets.agents``)::

    type: mcp
    url: https://agent.internal/mcp      # streamable HTTP, or:
    # command: python                    # stdio: launch the server (config only)
    # args: [-m, my_agent.mcp_server]
    # env: {MODEL: small}
    tool: ask
    arguments: {question: "{message}"}   # strings filled from {message} and
                                         # the example's inputs; "{k}" alone
                                         # passes k's value with its type
    headers: {Authorization: "Bearer ..."}   # HTTP only
    idle_close_seconds: 300              # close a session nobody has used for this long

The reply is the text content of the tool result; structured content (or
text that parses as a JSON object) is kept for ``response_fields``. A result with
``isError`` is an error. Calls carry the run's trace context in the request's
``_meta`` (``traceparent``), and over HTTP in the headers as well.

Needs the ``mcp`` package (``pip install 'potato-annotation[mcp]'``); it is
imported only when a session starts.
"""

import asyncio
import concurrent.futures
import json
import logging
import re
import threading
import time

from .base import AgentMessage, AgentProxyFactory, AgentResponse, BaseAgentProxy

logger = logging.getLogger(__name__)


class _Session:
    """One open MCP client session, served by its own event-loop thread.

    The SDK's transports are async context managers whose cancel scopes must
    be entered and left by the same task, so one long-lived task holds the
    session open and runs each call sent to it.
    """

    def __init__(self, open_transport, startup_timeout: float, idle_seconds: float = 300.0):
        self._open_transport = open_transport
        self._idle = idle_seconds
        self.closed = False
        self._loop = asyncio.new_event_loop()
        self._requests = None
        self._ready = concurrent.futures.Future()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True,
                                        name="potato-mcp-session")
        self._thread.start()
        self._main = asyncio.run_coroutine_threadsafe(self._serve(), self._loop)
        try:
            self._ready.result(timeout=startup_timeout)
        except BaseException:
            self.close()
            raise

    async def _serve(self):
        from mcp import ClientSession
        self._requests = asyncio.Queue()
        try:
            async with self._open_transport() as streams:
                read, write = streams[0], streams[1]
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    self._ready.set_result(True)
                    while True:
                        try:
                            job = await asyncio.wait_for(self._requests.get(), self._idle)
                        except asyncio.TimeoutError:
                            # Nobody ended the conversation (a live chat the
                            # annotator left): close rather than hold the
                            # connection, or a stdio server process, forever.
                            return
                        if job is None:
                            return
                        coro_fn, future = job
                        try:
                            future.set_result(await coro_fn(session))
                        except Exception as e:
                            # A tool's own failure is a result (isError), not
                            # an exception; an exception means the connection
                            # or the server is gone. Close, so the next
                            # message opens a new session.
                            future.set_exception(e)
                            return
        except Exception as e:
            if not self._ready.done():
                self._ready.set_exception(e)
            else:
                logger.warning("MCP session ended with an error", exc_info=True)
        finally:
            self.closed = True
            # Calls queued after the last one read would wait out their
            # timeout; fail them now so the caller opens a new session.
            while self._requests is not None and not self._requests.empty():
                job = self._requests.get_nowait()
                if job is not None and not job[1].done():
                    job[1].set_exception(_SessionClosed())
            self._loop.call_soon(self._loop.stop)

    def call(self, coro_fn, timeout: float):
        if self.closed:
            raise _SessionClosed()
        future = concurrent.futures.Future()
        try:
            self._loop.call_soon_threadsafe(self._requests.put_nowait, (coro_fn, future))
        except RuntimeError:  # the loop has stopped
            raise _SessionClosed()
        deadline = time.monotonic() + timeout
        while True:
            try:
                return future.result(timeout=0.2)
            except concurrent.futures.TimeoutError:
                # Closed with this call never read: the session ended
                # between the check above and the enqueue.
                if self.closed and not future.done():
                    raise _SessionClosed()
                if time.monotonic() > deadline:
                    raise

    def close(self):
        if not self.closed and self._requests is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._requests.put_nowait, None)
        try:
            self._main.result(timeout=10)
        except Exception:
            logger.debug("MCP session did not close cleanly", exc_info=True)
        if self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)


class _SessionClosed(Exception):
    """The session closed itself after sitting idle; open a new one."""


_WHOLE_FIELD = re.compile(r"^\{(\w+)\}$")


def _render(value, fields):
    """A string template filled from ``fields``; containers recursively.

    A template that is exactly one field, ``"{k}"``, passes that field's
    value through as it is, so a number or list keeps its type for a tool
    whose schema asks for one.
    """
    if isinstance(value, str):
        whole = _WHOLE_FIELD.match(value)
        if whole:
            if whole.group(1) not in fields:
                raise ValueError(f"MCP arguments could not be filled: no {whole.group(1)!r}")
            return fields[whole.group(1)]
        try:
            return value.format_map(fields)
        except (KeyError, IndexError, ValueError) as e:
            raise ValueError(f"MCP arguments could not be filled: {e}")
    if isinstance(value, dict):
        return {k: _render(v, fields) for k, v in value.items()}
    if isinstance(value, list):
        return [_render(v, fields) for v in value]
    return value


class MCPToolProxy(BaseAgentProxy):
    """An agent behind one MCP tool."""

    proxy_type = "mcp"

    def _initialize(self):
        self.url = self.config.get("url")
        self.command = self.config.get("command")
        if bool(self.url) == bool(self.command):
            raise ValueError("an mcp agent needs either url (streamable HTTP) or command (stdio)")
        self.tool = self.config.get("tool")
        if not self.tool:
            raise ValueError("an mcp agent needs the tool to call")
        self.arguments = self.config.get("arguments") or {"message": "{message}"}
        self.headers = dict(self.config.get("headers") or {})
        self.timeout = float(self.config.get("sandbox", {}).get("request_timeout_seconds", 60))
        self.idle_seconds = float(self.config.get("idle_close_seconds", 300))

    def start_session(self, task_description: str) -> dict:
        # Opened on the first message, once the caller has put its trace
        # headers on the context.
        return {"task_description": task_description}

    def _transport(self, session_context):
        if self.url:
            from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
            headers = {**self.headers, **(session_context.get("headers") or {})}

            def open_transport():
                client = create_mcp_http_client(headers=headers)
                # mcp 1.x builds its client with follow_redirects on, and
                # httpx strips only Authorization on a cross-host hop; 2.x
                # follows same-origin redirects only and ignores this.
                client.follow_redirects = False
                return _closing(client, streamable_http_client(self.url, http_client=client))
            return open_transport
        from mcp.client.stdio import StdioServerParameters, stdio_client
        import os
        env = self.config.get("env")
        params = StdioServerParameters(
            command=self.command, args=[str(a) for a in self.config.get("args") or []],
            env={**os.environ, **{k: str(v) for k, v in env.items()}} if env else None,
            cwd=self.config.get("cwd"))
        return lambda: stdio_client(params)

    def send_message(self, message: str, session_context: dict) -> AgentResponse:
        try:
            fields = {**(session_context.get("inputs") or {}), "message": message}
            arguments = _render(self.arguments, fields)
            headers = session_context.get("headers") or {}
            meta = {k: v for k, v in (("traceparent", headers.get("traceparent")),
                                      ("potato/run_id", headers.get("X-Potato-Run-Id"))) if v}

            async def call(s):
                return await s.call_tool(self.tool, arguments, meta=meta or None)
            try:
                result = self._session(session_context).call(call, self.timeout)
            except _SessionClosed:
                # Closed while idle, or the server went away: one new session.
                result = self._session(session_context).call(call, self.timeout)
        except ImportError:
            return _error("The mcp package is not installed "
                          "(pip install 'potato-annotation[mcp]').", "ImportError")
        except concurrent.futures.TimeoutError:
            return _error("The MCP agent did not answer in time.", "timeout")
        except Exception as e:
            logger.error("MCP agent call failed", exc_info=True)
            return _error(f"The MCP agent failed ({type(e).__name__}: {e}).", _error_name(e))

        text = "\n".join(getattr(block, "text", "") for block in (result.content or [])
                         if getattr(block, "type", "") == "text")
        structured = getattr(result, "structured_content", None)
        if structured is None:
            structured = getattr(result, "structuredContent", None)
        is_error = getattr(result, "is_error", None)
        if is_error is None:
            is_error = getattr(result, "isError", False)
        if is_error:
            return _error(f"The tool reported an error: {text[:300]}", "tool_error")
        if structured is None:
            # Many servers return a dict as JSON text only; read it as the
            # structured reply so response_fields can reach into it.
            try:
                parsed = json.loads(text)
                structured = parsed if isinstance(parsed, (dict, list)) else None
            except ValueError:
                structured = None
        return AgentResponse(message=AgentMessage(
            role="agent", content=text,
            metadata={"response": structured} if structured is not None else {}))

    def _session(self, session_context) -> "_Session":
        session = session_context.get("_mcp")
        if session is None or session.closed:
            if session is not None:
                session.close()
            session = _Session(self._transport(session_context), self.timeout, self.idle_seconds)
            session_context["_mcp"] = session
        return session

    def end_session(self, session_context: dict):
        session = session_context.pop("_mcp", None)
        if session is not None:
            session.close()


class _closing:
    """Enter the transport, and close the HTTP client it was handed after it."""

    def __init__(self, client, transport):
        self._client, self._transport = client, transport

    async def __aenter__(self):
        return await self._transport.__aenter__()

    async def __aexit__(self, *exc):
        try:
            return await self._transport.__aexit__(*exc)
        finally:
            await self._client.aclose()


def _error_name(e: BaseException) -> str:
    """The exception's class name, or that of the first one inside a group."""
    inner = getattr(e, "exceptions", None)
    if inner:
        return _error_name(inner[0])
    return type(e).__name__


def _error(content: str, name: str) -> AgentResponse:
    return AgentResponse(message=AgentMessage(role="error", content=content), error=name)


AgentProxyFactory.register("mcp", MCPToolProxy)
