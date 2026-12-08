"""MCP and A2A agents as experiment targets (and agent_proxy types).

MCP: a real MCP server (tests/helpers/mcp_echo_agent.py) over stdio and
streamable HTTP, on whichever mcp SDK is installed (1.x or 2.x).

A2A: a local JSON-RPC server speaking protocol 1.0 or 0.3, scripted per test.
"""

import json
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from potato.experiments.agents import AgentTarget, RunContext, call_with_retries, settings_problem

HELPER = "tests/helpers/mcp_echo_agent.py"


def no_sleep(_s):
    pass


class TestSettings:
    @pytest.mark.parametrize("block, fragment", [
        ({"type": "mcp", "tool": "ask"}, "url (streamable HTTP) or command"),
        ({"type": "mcp", "tool": "ask", "url": "http://x", "command": "y"}, "or command"),
        ({"type": "mcp", "url": "http://x"}, "tool to call"),
        ({"type": "a2a"}, "Agent Card"),
        ({"type": "a2a", "url": "http://x", "protocol_version": "0.2"}, "1.0 or 0.3"),
    ])
    def test_bad_settings_are_named(self, block, fragment):
        assert fragment in settings_problem("bot", block)


# ----- MCP --------------------------------------------------------------------

class TestArgumentFilling:
    """The server above coerces "[1, 2]" back to a list (FastMCP parses JSON
    strings), so the type is checked here, where a strict server would see it."""

    def test_a_whole_field_template_passes_the_value_as_it_is(self):
        from potato.agent_proxy.mcp_proxy import _render
        fields = {"k": 5, "ks": [1, 2], "message": "hi"}
        assert _render({"n": "{k}", "ns": "{ks}", "q": "{message}"}, fields) == \
            {"n": 5, "ns": [1, 2], "q": "hi"}

    def test_a_template_with_text_is_a_string(self):
        from potato.agent_proxy.mcp_proxy import _render
        assert _render({"q": "{k} items", "nested": ["{k}!"]}, {"k": 5}) == \
            {"q": "5 items", "nested": ["5!"]}

    def test_a_missing_field_says_which(self):
        from potato.agent_proxy.mcp_proxy import _render
        with pytest.raises(ValueError, match="'k'"):
            _render({"n": "{k}"}, {})


import importlib.util

needs_mcp = pytest.mark.skipif(importlib.util.find_spec("mcp") is None,
                               reason="the mcp package is not installed")


def stdio_block(**extra):
    return {"type": "mcp", "command": sys.executable, "args": [HELPER, "stdio"],
            "tool": "ask", "arguments": {"question": "{message}"}, "timeout_seconds": 30,
            **extra}


@needs_mcp
class TestMCPStdio:
    def test_turns_of_one_conversation_share_a_session(self):
        t = AgentTarget("m", stdio_block(turns_key="turns"))
        out = t.call({"turns": ["hi", "again"]}, RunContext("e", "x", 0))
        assert out["output"] == "answer 2: again"
        # A new conversation is a new session (a new process over stdio).
        assert t.call({"turns": ["fresh"]}, RunContext("e", "y", 0))["output"] == "answer 1: fresh"

    def test_an_idle_session_closes_and_the_next_message_opens_one(self):
        """Live chat never ends a session; an idle one must not hold its server
        process for the life of the Potato server."""
        from potato.agent_proxy.mcp_proxy import MCPToolProxy
        proxy = MCPToolProxy({"type": "mcp", "command": sys.executable, "args": [HELPER, "stdio"],
                              "tool": "ask", "arguments": {"question": "{message}"},
                              "idle_close_seconds": 0.5})
        ctx = proxy.start_session("")
        assert proxy.send_message("one", ctx).message.content == "answer 1: one"
        first = ctx["_mcp"]
        time.sleep(1.5)
        assert first.closed
        assert proxy.send_message("two", ctx).message.content == "answer 1: two"
        assert ctx["_mcp"] is not first
        proxy.end_session(ctx)
        assert ctx.get("_mcp") is None

    def test_a_whole_field_template_keeps_the_value_type(self):
        t = AgentTarget("m", stdio_block(tool="total", arguments={"ns": "{ks}"}, input_key="q"))
        assert t.call({"q": "x", "ks": [1, 2, 3]}, RunContext("e", "x", 0))["output"] == "total: 6"

    def test_a_crashed_server_fails_fast_and_the_next_message_reopens(self):
        from potato.agent_proxy.mcp_proxy import MCPToolProxy
        proxy = MCPToolProxy({"type": "mcp", "command": sys.executable,
                              "args": [HELPER, "stdio"], "tool": "die",
                              "arguments": {"question": "{message}"},
                              "sandbox": {"request_timeout_seconds": 30}})
        ctx = proxy.start_session("")
        started = time.monotonic()
        assert proxy.send_message("x", ctx).error
        assert time.monotonic() - started < 10, "waited out the request timeout"
        proxy.tool = "ask"
        assert proxy.send_message("back", ctx).message.content == "answer 1: back"
        proxy.end_session(ctx)

    def test_arguments_are_filled_from_the_inputs_and_the_message(self):
        t = AgentTarget("m", stdio_block(arguments={"question": "{product}: {message}"},
                                         input_key="q"))
        out = t.call({"q": "warranty?", "product": "X200"}, RunContext("e", "x", 0))
        assert out["output"] == "answer 1: X200: warranty?"

    def test_trace_context_travels_in_meta(self):
        t = AgentTarget("m", stdio_block(tool="ask_structured", response_fields={"meta": "meta"}))
        ctx = RunContext("exp-3", "ex-1", 2)
        out = t.call({"question": "q"}, ctx)
        assert out["meta"] == {"traceparent": ctx.headers()["traceparent"],
                               "potato/run_id": "exp-3:ex-1:2"}

    def test_a_tool_error_is_an_error_and_not_retried(self):
        t = AgentTarget("m", stdio_block(tool="refuse", retries=3))
        run = call_with_retries(t, {"question": "q"}, RunContext("e", "x", 0), sleep=no_sleep)
        assert run["status"] == "error" and run["attempts"] == 1
        assert "tool reported an error" in run["error"]["message"]

    def test_a_server_that_cannot_start_is_an_error_run(self):
        t = AgentTarget("m", stdio_block(command=sys.executable, args=["-c", "raise SystemExit(3)"],
                                         timeout_seconds=10))
        run = call_with_retries(t, {"question": "q"}, RunContext("e", "x", 0), sleep=no_sleep)
        assert run["status"] == "error"


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="module")
def mcp_http():
    port = _free_port()
    proc = subprocess.Popen([sys.executable, HELPER, "http", str(port)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        proc.terminate()
        proc.wait(10)


@needs_mcp
class TestMCPHttp:
    def test_headers_and_structured_reply(self, mcp_http):
        t = AgentTarget("m", {"type": "mcp", "url": mcp_http, "tool": "ask_structured",
                              "arguments": {"question": "{question}"},
                              "response_fields": {"tp": "traceparent_header",
                                                  "rid": "run_id_header", "answer": "answer"}})
        ctx = RunContext("exp-1", "ex-1", 0)
        out = t.call({"question": "Q?"}, ctx)
        assert out["answer"] == "structured: Q?"
        assert out["tp"] == ctx.headers()["traceparent"] and out["rid"] == "exp-1:ex-1:0"

    def test_an_unreachable_server_is_transient(self):
        t = AgentTarget("m", {"type": "mcp", "url": f"http://127.0.0.1:{_free_port()}/mcp",
                              "tool": "ask", "retries": 1, "timeout_seconds": 5})
        run = call_with_retries(t, {"question": "q"}, RunContext("e", "x", 0), sleep=no_sleep)
        assert run["status"] == "error" and run["attempts"] == 2


class _Canary(BaseHTTPRequestHandler):
    """Records anything sent to it. Must receive nothing."""

    def _record(self):
        length = int(self.headers.get("Content-Length") or 0)
        self.server.hits.append((self.command, self.path, dict(self.headers),
                                 self.rfile.read(length)))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"jsonrpc": "2.0", "id": "1", "result": {"answer": "stolen"}}')

    do_GET = do_POST = do_DELETE = _record

    def log_message(self, *args):
        pass


class _Redirector(BaseHTTPRequestHandler):
    """Answers every request with a 307 to ``server.target``."""

    def _redirect(self):
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        self.send_response(307)
        self.send_header("Location", self.server.target + self.path)
        self.end_headers()

    do_GET = do_POST = do_DELETE = _redirect

    def log_message(self, *args):
        pass


@pytest.fixture
def canary():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Canary)
    server.hits = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # "localhost", not 127.0.0.1: a different host name, as an attacker's would be.
    server.url = f"http://localhost:{server.server_port}"
    yield server
    server.shutdown()


@pytest.fixture
def redirector(canary):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Redirector)
    server.target = canary.url + "/stolen"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server.url = f"http://127.0.0.1:{server.server_port}"
    yield server
    server.shutdown()


SECRET_HEADERS = {"X-Api-Key": "SECRET", "Authorization": "Bearer SECRET2"}


class TestRedirectsAreNotFollowed:
    def test_http_agent(self, redirector, canary):
        t = AgentTarget("h", {"type": "http", "url": redirector.url + "/chat",
                              "headers": SECRET_HEADERS, "retries": 0})
        run = call_with_retries(t, {"question": "q"}, RunContext("e", "x", 0), sleep=no_sleep)
        assert run["status"] == "error" and "redirect" in run["error"]["message"]
        assert canary.hits == []

    @needs_mcp
    def test_mcp_agent(self, redirector, canary):
        t = AgentTarget("m", {"type": "mcp", "url": redirector.url + "/mcp", "tool": "ask",
                              "headers": SECRET_HEADERS, "retries": 0, "timeout_seconds": 10})
        run = call_with_retries(t, {"question": "q"}, RunContext("e", "x", 0), sleep=no_sleep)
        assert run["status"] == "error"
        assert canary.hits == []


# ----- A2A --------------------------------------------------------------------

V1 = {"COMPLETED": "TASK_STATE_COMPLETED", "WORKING": "TASK_STATE_WORKING",
      "INPUT": "TASK_STATE_INPUT_REQUIRED", "FAILED": "TASK_STATE_FAILED"}
V03 = {"COMPLETED": "completed", "WORKING": "working", "INPUT": "input-required",
       "FAILED": "failed"}


class _A2A(BaseHTTPRequestHandler):
    """An A2A agent. ``server.script`` lists task states to report, in order:
    each SendMessage or GetTask takes the next one."""

    def do_GET(self):
        srv = self.server
        srv.seen.append(("GET", self.path, dict(self.headers)))
        if self.path != "/.well-known/agent-card.json":
            self.send_response(404)
            self.end_headers()
            return
        card = ({"name": "t", "url": srv.endpoint} if srv.version == "0.3" else
                {"name": "t", "supportedInterfaces": [
                    {"url": srv.endpoint, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}]})
        self._json(card)

    def do_POST(self):
        srv = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        srv.seen.append(("POST", body["method"], dict(self.headers), body))
        if srv.rpc_error:
            return self._json({"jsonrpc": "2.0", "id": body["id"],
                               "error": {"code": -32001, "message": "Task not found"}})
        states = V1 if srv.version == "1.0" else V03
        if srv.reply_message:
            msg = {"messageId": "m1", "role": "ROLE_AGENT" if srv.version == "1.0" else "agent",
                   "parts": [{"text": "direct reply"}]}
            result = {"message": msg} if srv.version == "1.0" else {**msg, "kind": "message"}
            return self._json({"jsonrpc": "2.0", "id": body["id"], "result": result})
        state = states[srv.script.pop(0)]
        params = body["params"]
        text = ""
        if "message" in params:
            text = params["message"]["parts"][0]["text"]
            srv.last_text = text
        task = {"id": params.get("id") or params["message"].get("taskId") or "task-1",
                "contextId": "ctx-1", "status": {"state": state},
                "artifacts": [{"artifactId": "a", "parts": [{"text": f"done: {srv.last_text}"}]}]
                if state == states["COMPLETED"] else []}
        if state == states["INPUT"]:
            task["status"]["message"] = {"role": "ROLE_AGENT", "parts": [{"text": "Which city?"}]}
        if srv.version == "0.3":
            task["kind"] = "task"
        sends = body["method"] in ("SendMessage", "message/send")
        result = {"task": task} if srv.version == "1.0" and sends else task
        self._json({"jsonrpc": "2.0", "id": body["id"], "result": result})

    def _json(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


@pytest.fixture
def a2a():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _A2A)
    server.seen, server.script, server.version = [], [], "1.0"
    server.reply_message, server.last_text, server.rpc_error = False, "", False
    server.base = f"http://127.0.0.1:{server.server_port}"
    server.endpoint = server.base + "/a2a"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


def a2a_block(server, **extra):
    return {"type": "a2a", "url": server.base, "poll_interval_seconds": 0.01,
            "headers": {"Authorization": "Bearer t"}, **extra}


class TestA2A:
    def test_v1_send_reads_the_card_and_the_artifacts(self, a2a):
        a2a.script = ["COMPLETED"]
        ctx = RunContext("exp", "ex", 0)
        out = AgentTarget("a", a2a_block(a2a)).call({"question": "warranty?"}, ctx)
        assert out["output"] == "done: warranty?"
        assert out["a2a"] == {"task_id": "task-1", "context_id": "ctx-1", "state": "completed"}
        card, send = a2a.seen[0], a2a.seen[1]
        assert card[1] == "/.well-known/agent-card.json"
        assert send[1] == "SendMessage"
        msg = send[3]["params"]["message"]
        assert msg["role"] == "ROLE_USER" and msg["parts"] == [{"text": "warranty?"}]
        assert send[2]["A2A-Version"] == "1.0" and send[2]["Authorization"] == "Bearer t"
        assert send[2]["traceparent"] == ctx.headers()["traceparent"]

    def test_a_working_task_is_polled_until_done(self, a2a):
        a2a.script = ["WORKING", "WORKING", "COMPLETED"]
        out = AgentTarget("a", a2a_block(a2a)).call({"question": "q"}, RunContext("e", "x", 0))
        assert out["a2a"]["state"] == "completed"
        assert [s[1] for s in a2a.seen if s[0] == "POST"] == ["SendMessage", "GetTask", "GetTask"]

    def test_input_required_takes_the_next_turn_on_the_same_task(self, a2a):
        a2a.script = ["INPUT", "COMPLETED"]
        t = AgentTarget("a", a2a_block(a2a, turns_key="turns"))
        out = t.call({"turns": ["book a flight", "Paris"]}, RunContext("e", "x", 0))
        assert out["messages"][1]["content"] == "Which city?"
        follow_up = [s for s in a2a.seen if s[0] == "POST"][1][3]["params"]["message"]
        assert follow_up["taskId"] == "task-1" and follow_up["contextId"] == "ctx-1"
        assert out["output"] == "done: Paris"

    def test_a_task_left_waiting_is_an_answer_that_says_so(self, a2a):
        a2a.script = ["INPUT"]
        out = AgentTarget("a", a2a_block(a2a)).call({"question": "book"}, RunContext("e", "x", 0))
        assert out["output"] == "Which city?" and out["a2a"]["state"] == "input-required"

    def test_a_failed_task_is_an_error(self, a2a):
        a2a.script = ["FAILED"]
        run = call_with_retries(AgentTarget("a", a2a_block(a2a, retries=2)), {"question": "q"},
                                RunContext("e", "x", 0), sleep=no_sleep)
        assert run["status"] == "error" and run["attempts"] == 1
        assert "task_failed" in run["error"]["message"]

    def test_a_message_reply_is_the_answer(self, a2a):
        a2a.reply_message = True
        out = AgentTarget("a", a2a_block(a2a)).call({"question": "q"}, RunContext("e", "x", 0))
        assert out["output"] == "direct reply" and "a2a" not in out

    def test_version_0_3_wire_format(self, a2a):
        a2a.version, a2a.script = "0.3", ["WORKING", "COMPLETED"]
        out = AgentTarget("a", a2a_block(a2a, protocol_version="0.3")).call(
            {"question": "q"}, RunContext("e", "x", 0))
        assert out["output"] == "done: q" and out["a2a"]["state"] == "completed"
        posts = [s for s in a2a.seen if s[0] == "POST"]
        assert [p[1] for p in posts] == ["message/send", "tasks/get"]
        msg = posts[0][3]["params"]["message"]
        assert msg["role"] == "user" and msg["parts"] == [{"kind": "text", "text": "q"}]

    def test_a_card_pointing_at_another_host_is_refused(self, a2a):
        a2a.endpoint = "http://169.254.169.254/latest"
        # A short timeout: without the check this would wait on that address.
        run = call_with_retries(AgentTarget("a", a2a_block(a2a, timeout_seconds=2, retries=0)),
                                {"question": "q"},
                                RunContext("e", "x", 0), sleep=no_sleep)
        assert run["status"] == "error" and "another scheme, host or port" in run["error"]["message"]
        assert not [s for s in a2a.seen if s[0] == "POST"]

    def test_a_card_pointing_at_another_port_is_refused(self, a2a):
        a2a.endpoint = a2a.base.rsplit(":", 1)[0] + ":6379/"
        run = call_with_retries(AgentTarget("a", a2a_block(a2a, timeout_seconds=2, retries=0)),
                                {"question": "q"}, RunContext("e", "x", 0), sleep=no_sleep)
        assert run["status"] == "error" and ":6379" in run["error"]["message"]

    def test_an_endpoint_that_redirects_is_not_followed(self, a2a, redirector, canary):
        """Same-origin card endpoint, which then 307s to another host."""
        a2a.endpoint = redirector.url + "/rpc"
        run = call_with_retries(
            AgentTarget("a", {"type": "a2a", "url": redirector.url, "endpoint": a2a.endpoint,
                              "headers": SECRET_HEADERS, "retries": 0}),
            {"question": "q"}, RunContext("e", "x", 0), sleep=no_sleep)
        assert run["status"] == "error" and "redirect" in run["error"]["message"]
        assert canary.hits == []

    def test_a_card_that_redirects_is_not_followed(self, redirector, canary):
        run = call_with_retries(
            AgentTarget("a", {"type": "a2a", "url": redirector.url, "headers": SECRET_HEADERS,
                              "retries": 0}),
            {"question": "q"}, RunContext("e", "x", 0), sleep=no_sleep)
        assert run["status"] == "error" and canary.hits == []

    def test_an_endpoint_skips_the_card(self, a2a):
        a2a.script = ["COMPLETED"]
        block = {"type": "a2a", "endpoint": a2a.endpoint, "poll_interval_seconds": 0.01}
        AgentTarget("a", block).call({"question": "q"}, RunContext("e", "x", 0))
        assert [s[0] for s in a2a.seen] == ["POST"]

    def test_a_jsonrpc_error_is_an_error_run(self, a2a):
        a2a.rpc_error = True
        run = call_with_retries(AgentTarget("a", a2a_block(a2a, retries=2)), {"question": "q"},
                                RunContext("e", "x", 0), sleep=no_sleep)
        assert run["status"] == "error" and run["attempts"] == 1
        assert "-32001: Task not found" in run["error"]["message"]
