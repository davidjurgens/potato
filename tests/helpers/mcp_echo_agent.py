"""A tiny agent behind MCP tools, for the experiment-agent tests.

    python tests/helpers/mcp_echo_agent.py stdio
    python tests/helpers/mcp_echo_agent.py http <port>

Tools:
- ``ask(question)``: "answer <n>: <question>", counting calls in this
  process. Over stdio one process is one session, so a test can see that
  the turns of one conversation share it and the next conversation does not.
- ``ask_structured(question)``: structured content with the trace headers
  and ``_meta`` the call arrived with.
- ``refuse(question)``: raises, so the result is an error.
- ``total(ns: list[int])``: needs a real list.
- ``die(question)``: the process exits mid-call.

Runs on the mcp 1.x (FastMCP) and 2.x (MCPServer) SDKs.
"""

import sys

try:
    from mcp.server.mcpserver import MCPServer as Server, Context
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as Server, Context

server = Server("echo-agent")
_TURNS = {"n": 0}


@server.tool()
def ask(question: str) -> str:
    _TURNS["n"] += 1
    return f"answer {_TURNS['n']}: {question}"


@server.tool()
def ask_structured(question: str, ctx: Context) -> dict:
    request = getattr(ctx.request_context, "request", None)
    headers = dict(request.headers) if request is not None else {}
    meta = ctx.request_context.meta
    meta = meta.model_dump() if hasattr(meta, "model_dump") else dict(meta or {})
    return {"answer": f"structured: {question}",
            "traceparent_header": headers.get("traceparent", ""),
            "run_id_header": headers.get("x-potato-run-id", ""),
            "meta": {k: v for k, v in meta.items() if k in ("traceparent", "potato/run_id")}}


@server.tool()
def refuse(question: str) -> str:
    raise ValueError("I will not answer that")


@server.tool()
def total(ns: list[int]) -> str:
    """Typed argument: the string "[1, 2]" is not a list (pydantic would coerce "5" to 5)."""
    return f"total: {sum(ns)}"


@server.tool()
def die(question: str) -> str:
    """The server process exits mid-call (a crash)."""
    import os
    os._exit(1)


if __name__ == "__main__":
    if sys.argv[1] == "http":
        import uvicorn
        uvicorn.run(server.streamable_http_app(), host="127.0.0.1", port=int(sys.argv[2]),
                    log_level="warning")
    else:
        server.run("stdio")
