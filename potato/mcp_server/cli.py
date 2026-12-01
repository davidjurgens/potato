"""
`potato mcp` — run Potato's MCP server.

    potato mcp serve                 # stdio, rooted at the current directory
    potato mcp serve --root ./myproj
    potato mcp connect --url URL     # add a running instance's tools
    potato mcp tools                 # list the tools, no SDK needed
    potato mcp config                # emit a client config block to paste

`serve` speaks stdio, which is what Claude Code, Codex and Cursor connect over.
It writes nothing to stdout except protocol traffic -- logging goes to stderr,
because a stray print corrupts the stream and the failure looks like the server
never started.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from typing import List, Optional


def _configure_logging(verbose: bool) -> None:
    """Send all logging to stderr. stdout belongs to the protocol."""
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.WARNING,
        stream=sys.stderr,
        format="%(levelname)s %(name)s: %(message)s",
    )


def cmd_serve(args) -> int:
    from potato.mcp_server.server import build_server, sdk_problem

    problem = sdk_problem()
    if problem:
        print(problem, file=sys.stderr)
        return 1

    root = os.path.realpath(args.root)
    if not os.path.isdir(root):
        print(f"--root is not a directory: {root}", file=sys.stderr)
        return 1

    _configure_logging(args.verbose)
    print(f"Potato MCP server starting, rooted at {root}", file=sys.stderr)

    server = build_server(root=root)
    server.run(transport="stdio")
    return 0


def cmd_tools(args) -> int:
    """List the tools without importing the SDK.

    Useful for checking what is on offer before wiring up a client, and for
    confirming an install is sane when `serve` will not start.
    """
    from potato.mcp_server import tools_local as local

    from potato.mcp_server.server import TOOL_DESCRIPTIONS, tool_name

    tools = [(tool_name(name), description.split("\n\n")[0])
             for name, description in TOOL_DESCRIPTIONS.items()]

    if args.json:
        print(json.dumps([{"name": n, "description": d} for n, d in tools], indent=2))
        return 0

    print("Potato MCP tools:\n")
    for name, description in tools:
        print(f"  {name:34} {description}")
    print(f"\nRegistries behind them: {len(local.list_annotation_types())} annotation "
          f"types, {len(local.list_display_types())} display types, "
          f"{len(local.list_config_keys())} documented config keys.")
    return 0


CLIENTS = ("claude-code", "claude-desktop", "cursor", "codex")


def _toml_string(value: str) -> str:
    return json.dumps(value)  # a JSON string is a valid TOML basic string


def _client_block(client: str, name: str, *, command=None, args=None,
                  url=None, token_env=None) -> str:
    """The config text each client reads, for stdio or for a URL."""
    if client == "codex":
        lines = [f"[mcp_servers.{name}]"]
        if url:
            lines.append(f"url = {_toml_string(url)}")
            if token_env:
                lines.append(f"bearer_token_env_var = {_toml_string(token_env)}")
        else:
            lines.append(f"command = {_toml_string(command)}")
            lines.append("args = [" + ", ".join(_toml_string(a) for a in args) + "]")
        return "\n".join(lines)
    entry: dict = {}
    if url and client == "cursor":
        entry = {"url": url}
        if token_env:
            entry["headers"] = {"Authorization": f"Bearer ${{env:{token_env}}}"}
    elif url:
        entry = {"type": "http", "url": url}
        if token_env:
            entry["headers"] = {"Authorization": f"Bearer ${{{token_env}}}"}
    else:
        entry = {"command": command, "args": args}
    return json.dumps({"mcpServers": {name: entry}}, indent=2)


_WHERE = {
    "claude-code": ".mcp.json in the project (or `claude mcp add`)",
    "claude-desktop": "claude_desktop_config.json (Settings > Developer > Edit Config)",
    "cursor": ".cursor/mcp.json in the project, or ~/.cursor/mcp.json",
    "codex": "~/.codex/config.toml",
}


def cmd_config(args) -> int:
    """Print a client config block for this machine."""
    client = getattr(args, "client", None) or "claude-code"
    url = getattr(args, "url", None)
    token_env = "POTATO_AGENT_TOKEN"
    if url:
        from potato.mcp_server.connect import RemoteError, check_url

        try:
            check_url(url)
        except RemoteError as e:
            print(f"Warning: {e}", file=sys.stderr)
    if url and client == "claude-desktop":
        # Its config file starts local processes only; a remote server is a
        # connector added by URL in the app, which signs in with OAuth. For a
        # token instead, the stdio bridge forwards to the study.
        base = url.rstrip("/")
        if base.endswith("/mcp"):
            base = base[:-len("/mcp")]
        block = json.loads(_client_block(
            client, "potato", command=sys.executable,
            args=["-m", "potato", "mcp", "connect", "--url", base]))
        block["mcpServers"]["potato"]["env"] = {token_env: "<token>"}
        print(json.dumps(block, indent=2))
        print(f"\nSave in {_WHERE[client]} and put a token from `potato mcp "
              f"issue-token` in place of <token>. To sign in with OAuth instead, "
              f"add {base}/mcp as a custom connector (Settings > Connectors); the "
              f"study needs mcp.oauth turned on.", file=sys.stderr)
        return 0
    if url:
        endpoint = url.rstrip("/")
        if not endpoint.endswith("/mcp"):
            endpoint += "/mcp"
        print(_client_block(client, "potato", url=endpoint, token_env=token_env))
        hint = (f"\nSave in {_WHERE[client]}. Set {token_env} to a token from "
                f"`potato mcp issue-token`, or leave the header out and sign in "
                f"with OAuth if the study turns on mcp.oauth.")
        if client == "claude-code":
            hint += (f"\nOr run:\n  claude mcp add --transport http potato {endpoint} "
                     f"--header \"Authorization: Bearer ${token_env}\"")
        print(hint, file=sys.stderr)
        return 0

    root = os.path.realpath(args.root)
    cmd_args = ["-m", "potato", "mcp", "serve", "--root", root]
    print(_client_block(client, "potato", command=sys.executable, args=cmd_args))
    hint = f"\nSave in {_WHERE[client]}."
    if client == "claude-code":
        hint += ("\nOr run:\n  claude mcp add potato -- "
                 f"{sys.executable} -m potato mcp serve --root {root}")
    print(hint, file=sys.stderr)
    return 0


def cmd_connect(args) -> int:
    """Serve a remote instance's MCP surface over stdio."""
    from potato.mcp_server.connect import RemoteError, build_connected_server, summarize
    from potato.mcp_server.server import sdk_problem

    problem = sdk_problem()
    if problem:
        print(problem, file=sys.stderr)
        return 1

    token = args.token or os.environ.get("POTATO_AGENT_TOKEN")
    if args.token:
        print("Warning: --token is visible to other users of this machine in "
              "the process list. Set POTATO_AGENT_TOKEN instead.", file=sys.stderr)
    if not token:
        print(
            "An agent token is required. Pass --token, or set "
            "POTATO_AGENT_TOKEN.\nIssue one on the server with:\n"
            "  potato mcp issue-token --config config.yaml --name <agent> "
            "--role <role>",
            file=sys.stderr,
        )
        return 1

    _configure_logging(args.verbose)

    try:
        server, manifest = build_connected_server(args.url, token, root=args.root)
    except RemoteError as e:
        print(str(e), file=sys.stderr)
        if sys.stdin.isatty():
            return 1
        # Under an MCP client, exiting shows only "Connection closed". Serve
        # the local tools and say why the study's are missing.
        from potato.mcp_server.connect import build_unconnected_server

        build_unconnected_server(args.url, str(e), root=args.root).run(transport="stdio")
        return 1

    print(summarize(manifest), file=sys.stderr)
    server.run(transport="stdio")
    return 0


def _load_task_config(config_file: str) -> dict:
    import yaml

    with open(config_file, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}
    # Tokens live under task_dir, which is relative to the config.
    task_dir = config.get("task_dir") or "."
    if not os.path.isabs(task_dir):
        config["task_dir"] = os.path.normpath(
            os.path.join(os.path.dirname(os.path.abspath(config_file)), task_dir)
        )
    return config


def cmd_issue_token(args) -> int:
    """Mint an agent token for a task."""
    from potato.server_utils.agent_tokens import issue_token, token_file_path

    if not os.path.isfile(args.config):
        print(f"Config file not found: {args.config}", file=sys.stderr)
        return 1

    config = _load_task_config(args.config)
    tools = None
    if getattr(args, "tools", None):
        tools = [t.strip() for t in args.tools.split(",") if t.strip()]
    try:
        token = issue_token(args.name, role=args.role, note=args.note, config=config,
                            machine_id=getattr(args, "machine_id", "") or "",
                            tools=tools, expires_in=getattr(args, "expires", None))
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 1

    machine_id = getattr(args, "machine_id", "") or ""
    print(token)
    writes = (f"Records annotations as the machine annotator {machine_id!r}."
              if machine_id else
              "Bound to no machine annotator, so it can read and operate but "
              "cannot record annotations. Reissue with --machine-id to let it.")
    limits = []
    if tools:
        limits.append(f"limited to {', '.join(tools)}")
    if getattr(args, "expires", None):
        limits.append(f"expires in {args.expires}")
    print(
        f"\nIssued to {args.name!r} with the {args.role!r} role"
        + (f", {'; '.join(limits)}" if limits else "") + f".\n{writes}\n"
        f"Recorded in {token_file_path(config)} as a hash -- this is the only "
        f"time the token itself is shown.\n\n"
        f"Use it as:  Authorization: Bearer {token[:8]}...",
        file=sys.stderr,
    )
    return 0


def cmd_list_tokens(args) -> int:
    from potato.server_utils.agent_tokens import TokenRecord, list_tokens

    config = _load_task_config(args.config)
    records = list_tokens(config)
    if args.json:
        print(json.dumps(records, indent=2))
        return 0

    if not records:
        print("No agent tokens issued for this task.")
        return 0
    print(f"{'NAME':20} {'ROLE':12} {'WRITES AS':16} {'CREATED':22} {'EXPIRES':22} STATUS")
    for record in records:
        status = "revoked" if record["revoked"] else "active"
        if status == "active" and TokenRecord(**record).is_expired():
            status = "expired"
        tools = record.get("tools")
        print(f"{record['name']:20} {record['role']:12} "
              f"{(record.get('machine_id') or '-'):16} {record['created']:22} "
              f"{(record.get('expires') or 'never'):22} {status}"
              + (f"  tools: {', '.join(tools)}" if tools else ""))
    return 0



def cmd_revoke_token(args) -> int:
    from potato.server_utils.agent_tokens import revoke_token

    config = _load_task_config(args.config)
    count = revoke_token(args.name, config)
    print(f"Revoked {count} token(s) issued to {args.name!r}.")
    return 0 if count else 1


def cmd_grants(args) -> int:
    """List OAuth grants: the connectors an admin approved."""
    from datetime import datetime, timezone

    from potato.mcp_server import oauth_store

    config = _load_task_config(args.config)
    grants = oauth_store.list_grants(config, include_revoked=args.all)
    if args.json:
        print(json.dumps(grants, indent=2, default=str))
        return 0
    if not grants:
        print("No OAuth connections." if not args.all else "No OAuth grants recorded.")
        return 0

    def day(ts):
        return (datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%d")
                if ts else "never")

    print(f"{'GRANT':20} {'CONNECTOR':24} {'WRITES AS':16} {'ROLE':12} "
          f"{'LAST USED':11} {'EXPIRES':11} STATUS")
    for g in grants:
        status = "revoked" if g.get("revoked_at") else (
            "active" if oauth_store.grant_is_live(g) else "expired")
        print(f"{g['grant_id']:20} {str(g.get('client_name') or g['client_id'])[:24]:24} "
              f"{(g.get('machine_id') or '-'):16} {g['role']:12} "
              f"{day(g.get('last_used_at')):11} {day(g.get('expires_at')):11} {status}")
    return 0


def cmd_revoke_grant(args) -> int:
    from potato.mcp_server import oauth_store

    config = _load_task_config(args.config)
    if oauth_store.revoke_grant(config, args.grant_id):
        print(f"Revoked {args.grant_id}. Its tokens stopped working immediately.")
        return 0
    print(f"No active grant {args.grant_id!r}.", file=sys.stderr)
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="potato mcp",
        description="Run Potato's MCP server for coding agents.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="Run the MCP server over stdio")
    serve.add_argument(
        "--root",
        default=".",
        help="Directory the server may read and write (default: cwd)",
    )
    serve.add_argument("-v", "--verbose", action="store_true", help="Debug logging")
    serve.set_defaults(func=cmd_serve)

    tools = sub.add_parser("tools", help="List the tools this server exposes")
    tools.add_argument("--json", action="store_true", help="Emit JSON")
    tools.set_defaults(func=cmd_tools)

    config = sub.add_parser("config", help="Print a client config block")
    config.add_argument("--root", default=".", help="Project directory")
    config.add_argument("--client", default="claude-code", choices=CLIENTS,
                        help="Which client's format to print (default: claude-code)")
    config.add_argument("--url", help="A running study's address, to connect "
                        "over HTTP at <url>/mcp instead of running a local server")
    config.set_defaults(func=cmd_config)

    connect = sub.add_parser(
        "connect",
        help="Serve a running instance's MCP surface over stdio",
    )
    connect.add_argument("--url", required=True, help="Base URL of the instance")
    connect.add_argument(
        "--token",
        help="Agent token. Prefer $POTATO_AGENT_TOKEN: a value given here "
             "shows in the process list",
    )
    connect.add_argument(
        "--root", default=".",
        help="Local directory for the authoring tools (default: cwd)",
    )
    connect.add_argument("-v", "--verbose", action="store_true", help="Debug logging")
    connect.set_defaults(func=cmd_connect)

    issue = sub.add_parser(
        "issue-token", help="Mint an agent token for a live task's MCP surface"
    )
    issue.add_argument("--config", required=True, help="Task config.yaml")
    issue.add_argument("--name", required=True, help="Who the token is for")
    issue.add_argument(
        "--role", default="annotator",
        choices=["admin", "adjudicator", "annotator"],
        help="Role the token carries (default: annotator)",
    )
    issue.add_argument("--note", default="", help="Free-text note")
    issue.add_argument(
        "--machine-id", default="",
        help="Declared machine annotator (machine_annotators) the token records "
             "annotations as. Without it the token cannot record annotations")
    issue.add_argument(
        "--tools", default="",
        help="Comma-separated subset of mcp.tools this token may call")
    issue.add_argument(
        "--expires", default=None,
        help="Lifetime such as 30d, 12h, 90m or 2w (default: never)")
    issue.set_defaults(func=cmd_issue_token)

    tokens = sub.add_parser("tokens", help="List agent tokens for a task")
    tokens.add_argument("--config", required=True, help="Task config.yaml")
    tokens.add_argument("--json", action="store_true", help="Emit JSON")
    tokens.set_defaults(func=cmd_list_tokens)

    revoke = sub.add_parser("revoke-token", help="Revoke an agent's tokens")
    revoke.add_argument("--config", required=True, help="Task config.yaml")
    revoke.add_argument("--name", required=True, help="Whose tokens to revoke")
    revoke.set_defaults(func=cmd_revoke_token)

    grants = sub.add_parser("grants", help="List OAuth connections an admin approved")
    grants.add_argument("--config", required=True, help="Task config.yaml")
    grants.add_argument("--all", action="store_true", help="Include revoked grants")
    grants.add_argument("--json", action="store_true", help="Emit JSON")
    grants.set_defaults(func=cmd_grants)

    revoke_grant = sub.add_parser("revoke-grant", help="End an OAuth connection")
    revoke_grant.add_argument("--config", required=True, help="Task config.yaml")
    revoke_grant.add_argument("grant_id", help="The grant id `potato mcp grants` shows")
    revoke_grant.set_defaults(func=cmd_revoke_grant)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
