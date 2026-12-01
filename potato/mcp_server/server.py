"""
The MCP server: registers Potato's local tools, resources and prompt.

Tools are the thin wrappers in `tools_local`, plus `render_task_screenshot`,
which is the one that needs a browser and returns an image.

Two of these carry most of the value. `validate_config` is why an agent
converges rather than guessing: it is the server's own validator, so satisfying
it means the config really works. `render_task_screenshot` is why this is worth
being an MCP server rather than another document: the agent sees the page it
built, and gets the browser's uncaught exceptions with it.

Writes are confined to `--root`. Nothing here reaches a running Potato instance;
that is a separate, config-gated surface.
"""

from __future__ import annotations

import logging
import os
from typing import Annotated, Any, Dict, Iterable, List, Optional

from pydantic import Field

try:  # The SDK is optional: `potato mcp tools` lists tools without it.
    from mcp.server.mcpserver import Context
except Exception:  # noqa: BLE001 - absent, 1.x, or broken
    Context = Any  # type: ignore[misc,assignment]

logger = logging.getLogger(__name__)

INSTALL_HINT = (
    "The MCP SDK is not installed. Install it with:\n"
    "    pip install 'potato-annotation[mcp]'"
)

SERVER_NAME = "potato"

#: Every tool is published as ``potato__<method>``. Clients that put several
#: servers' tools in one list (Claude Code, Cursor) then never confuse
#: Potato's ``validate_config`` with another server's. Config (`mcp.tools`)
#: and the HTTP routes keep the bare method name.
TOOL_PREFIX = "potato__"

#: The oldest SDK this server is written against. 2.0 renamed FastMCP to
#: MCPServer; 2.3 is the first release with the request-state and Apps APIs
#: the HTTP surface uses.
MIN_SDK = (2, 3)


def tool_name(method: str) -> str:
    """The published name of a tool: ``validate_config`` -> ``potato__validate_config``."""
    return method if method.startswith(TOOL_PREFIX) else TOOL_PREFIX + method

INSTRUCTIONS = """\
Potato is a web annotation platform for NLP research. Tasks are defined by a
single YAML config.

The loop that works:

  1. potato__list_examples(...) to find a shipped project close to the task,
     and potato__get_example(name) to read its config. Copying a config that
     runs beats assembling one from field lists.
  2. potato__describe_annotation_type(name) for each scheme you add or change.
     Its `example` is a scheme taken from a config that runs.
     potato__list_annotation_types() lists them all.
  3. Write the config. Put this line at the top so editors validate it live:
     # yaml-language-server: $schema=https://potatoannotator.readthedocs.io/en/latest/schemas/potato-config.schema.json
  4. potato__validate_config(path), the server's own validator. Fix what it
     reports and run it again. potato__validate_data(path) checks the data
     files against item_properties.
  5. potato__render_task_screenshot(path) boots the task in a browser and
     returns the annotation page plus any errors the browser hit. A config can
     validate cleanly and still render a broken interface, and the screenshot
     shows it.

Four keys are always required: annotation_task_name, task_dir,
output_annotation_dir, item_properties (with id_key and text_key). A data source
is also required: data_files, data_directory, or data_sources.

Paths are resolved against task_dir, and anything resolving outside it is
rejected.
"""
#: Every local tool and what an agent is told about it. `potato mcp tools`
#: prints the first line of each, so the two cannot drift apart, and it needs
#: no SDK to do so.
TOOL_DESCRIPTIONS = {
    "list_annotation_types": (
        "List every annotation type Potato supports, with a one-line "
        "description and its required fields."
    ),
    "describe_annotation_type": (
        "Fields and a working example for one annotation type.\n\n"
        "The `example` is a scheme from a shipped config that uses this type, "
        "so it is known to run."
    ),
    "list_display_types": (
        "List every `instance_display` field type (text, image, audio, ...)."
    ),
    "describe_display_type": (
        "Required and optional keys for one `instance_display` field type."
    ),
    "list_plugins": (
        "Installed plugins, read from package metadata without importing them."
        "\n\nPass `name` to load one plugin and list the annotation and "
        "display types it adds. A plugin's types work only in a config that "
        "lists the plugin under `plugins:`."
    ),
    "list_config_keys": (
        "List the documented top-level config keys, optionally for one "
        "category.\n\nWithout a category it returns every key. "
        "describe_config_key answers about one."
    ),
    "describe_config_key": (
        "Describe one config key by dotted path, e.g. "
        "`attention_checks.frequency`: type, default, example and sub-keys."
    ),
    "get_config_schema": (
        "The config JSON Schema for one key, by dotted path.\n\n"
        "Without `key` it returns the top-level key names and what is "
        "required. `full=true` returns the whole schema, which is very large."
    ),
    "list_examples": (
        "Find shipped example projects. Filters combine with AND.\n\n"
        "Start here: copying a working example beats assembling a config from "
        "field lists. A filter that matches nothing says which one and what "
        "it accepts."
    ),
    "get_example": (
        "Read one example's full config, by the `name` list_examples returns "
        "(`classification/likert`)."
    ),
    "validate_config": (
        "Validate a config with the server's own validator, the same check "
        "`potato start` runs.\n\n"
        "Pass a path relative to the server root, or the YAML text. Returns "
        "errors, unrecognized keys and other warnings. Run it after every edit."
    ),
    "validate_data": (
        "Check a config's data files against its item_properties.\n\n"
        "Reads every data file the config names and reports rows without the "
        "id_key or text_key, duplicate ids, unreadable lines and the fields "
        "the items carry. validate_config checks that the files exist; this "
        "checks what is in them."
    ),
    "preview_config": (
        "Show what a config declares: schemes, labels, keybindings and their "
        "conflicts.\n\nNo server is started; render_task_screenshot shows the "
        "real page."
    ),
    "render_task_screenshot": (
        "Boot the task, screenshot one page, and report browser errors.\n\n"
        "Returns the image plus every uncaught exception, console.error and "
        "failed request. Most annotation UI is built by JavaScript after the "
        "HTML arrives, so a config that validates can still render a broken "
        "page, and this is the only check that sees it. Needs Playwright."
    ),
}


def _compact(result: Any) -> str:
    """A tool result as compact JSON.

    FastMCP indents JSON results by two spaces, and every tool used to
    advertise an output schema that said only "an object". Returning text
    drops both. The full config schema is a third smaller this way.
    """
    import json

    return json.dumps(result, ensure_ascii=False, default=str,
                      separators=(",", ":"))


def sdk_problem() -> Optional[str]:
    """Why the server cannot start on the installed SDK, or None if it can.

    mcp 2.0 renamed FastMCP to MCPServer and needs Python 3.10. An environment
    that still has a 1.x SDK imports `mcp` happily and then fails on the first
    2.x name, so the version is checked here, with the pip command to fix it,
    rather than surfacing as a bare ImportError from inside the server.
    """
    import sys

    if sys.version_info < (3, 10):
        return ("Potato's MCP server needs Python 3.10 or newer (the MCP SDK "
                "2.x requires it); this is Python %d.%d." % sys.version_info[:2])
    try:
        import mcp  # noqa: F401
    except ImportError:
        return INSTALL_HINT
    try:
        from importlib.metadata import version
        installed = version("mcp")
    except Exception:
        installed = None
    try:
        from mcp.server.mcpserver import MCPServer  # noqa: F401
    except ImportError:
        return (
            "Potato's MCP server needs the 2.x MCP SDK, and this environment "
            "has %s. Upgrade with:\n    pip install 'mcp>=%d.%d,<3'"
            % ("mcp " + installed if installed else "an older mcp release",
               *MIN_SDK)
        )
    if installed:
        try:
            parts = tuple(int(p) for p in installed.split(".")[:2])
        except ValueError:
            parts = MIN_SDK
        if parts < MIN_SDK:
            return ("Potato's MCP server needs mcp %d.%d or newer, and this "
                    "environment has mcp %s. Upgrade with:\n"
                    "    pip install 'mcp>=%d.%d,<3'"
                    % (*MIN_SDK, installed, *MIN_SDK))
    return None


def check_sdk_available() -> bool:
    return sdk_problem() is None


def _resolve(root: str, path: str) -> Optional[str]:
    """Resolve `path` under `root`, or None if it escapes.

    The agent chooses these paths, so they are checked rather than trusted --
    the same rule `validate_path_security()` applies to config paths.
    """
    candidate = os.path.realpath(os.path.join(root, path))
    root_real = os.path.realpath(root)
    if candidate == root_real or candidate.startswith(root_real + os.sep):
        return candidate
    return None


#: A small mark for clients that show server and tool icons. Inline, so it
#: needs no network and no packaged file.
_ICON_SVG = (
    "data:image/svg+xml;base64,"
    "PHN2ZyB4bWxucz0naHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmcnIHZpZXdCb3g9JzAgMCAz"
    "MiAzMic+PGVsbGlwc2UgY3g9JzE2JyBjeT0nMTcnIHJ4PScxMScgcnk9JzEzJyBmaWxsPScj"
    "YjU4NjNiJy8+PGNpcmNsZSBjeD0nMTInIGN5PScxMycgcj0nMS42JyBmaWxsPScjNmI0YTFm"
    "Jy8+PGNpcmNsZSBjeD0nMjAnIGN5PScyMCcgcj0nMS4zJyBmaWxsPScjNmI0YTFmJy8+PGNp"
    "cmNsZSBjeD0nMTQnIGN5PScyMycgcj0nMScgZmlsbD0nIzZiNGExZicvPjwvc3ZnPg=="
)


def server_icons():
    from mcp.types import Icon

    return [Icon(src=_ICON_SVG, mime_type="image/svg+xml", sizes=["any"])]


def _annotations(read_only: bool = True, destructive: bool = False,
                 idempotent: bool = True, open_world: bool = False):
    from mcp.types import ToolAnnotations

    return ToolAnnotations(read_only_hint=read_only, destructive_hint=destructive,
                           idempotent_hint=idempotent, open_world_hint=open_world)


def _title(method: str) -> str:
    return method.replace("_", " ").capitalize()


def build_server(root: Optional[str] = None, *, filesystem: bool = True,
                 instructions: Optional[str] = None,
                 authoring: Optional[Iterable[str]] = None, **server_kwargs):
    """Construct the MCP server with the authoring tools.

    `filesystem=False` is the HTTP surface: a remote caller has no business
    naming paths on the study server's disk, so the tools that take a path
    (`preview_config`, `validate_data`, `render_task_screenshot`) are left out
    and `validate_config` takes YAML text only, checked sealed from the
    server's environment and disk.

    `authoring` names the authoring tools to register; None registers all of
    them. The study server passes the ones mcp.tools grants.

    Raises ImportError without the SDK.
    """
    from mcp.server.mcpserver import MCPServer

    from potato import __version__

    # serverInfo.version was "": a client could not say which Potato it spoke to.
    server_kwargs.setdefault("version", __version__)
    mcp_server = MCPServer(
        SERVER_NAME,
        title="Potato",
        instructions=instructions or INSTRUCTIONS,
        website_url="https://potatoannotator.readthedocs.io/",
        icons=server_icons(),
        **server_kwargs,
    )
    register_authoring_tools(mcp_server, root=root, filesystem=filesystem,
                             only=authoring)
    return mcp_server


def register_authoring_tools(mcp_server, root: Optional[str] = None,
                             filesystem: bool = True,
                             only: Optional[Iterable[str]] = None) -> None:
    """Add the authoring tools, resources and prompt to `mcp_server`.

    With `only`, tools not named in it are left out.
    """
    only = None if only is None else set(only)
    from potato.mcp_server import tools_local as local

    root_dir = os.path.realpath(root or os.getcwd())

    def _outside(path: str) -> Dict[str, Any]:
        return {
            "error": f"{path!r} is outside the server root ({root_dir}).",
            "hint": "Start the server with --root pointing at your project.",
        }

    def tool(read_only: bool = True):
        """Register a tool under its TOOL_DESCRIPTIONS entry.

        Every tool here only reads, except render_task_screenshot, which boots
        the task and so may write its output directory.
        """
        def register(fn):
            if only is not None and fn.__name__ not in only:
                return fn
            mcp_server.add_tool(
                fn,
                name=tool_name(fn.__name__),
                title=_title(fn.__name__),
                description=TOOL_DESCRIPTIONS[fn.__name__],
                annotations=_annotations(read_only=read_only),
                structured_output=False,
            )
            return fn
        return register

    # ------------------------------------------------------------- discovery --

    @tool()
    def list_annotation_types() -> str:
        return _compact(local.list_annotation_types())

    @tool()
    def describe_annotation_type(
        name: Annotated[str, Field(description="An annotation type, e.g. radio, span, likert")],
    ) -> str:
        return _compact(local.describe_annotation_type(name))

    @tool()
    def list_display_types() -> str:
        return _compact(local.list_display_types())

    @tool()
    def list_plugins(
        name: Annotated[Optional[str], Field(
            description="One installed plugin to load and describe")] = None,
    ) -> str:
        return _compact(local.list_plugins(name))

    @tool()
    def describe_display_type(
        name: Annotated[str, Field(description="A display type, e.g. image, audio, dialogue")],
    ) -> str:
        return _compact(local.describe_display_type(name))

    @tool()
    def list_config_keys(
        category: Annotated[Optional[str], Field(description=(
            "Matched without case, exactly or as a substring: 'auth' finds "
            "'Authentication / Login'. An unknown one returns the categories."
        ))] = None,
    ) -> str:
        return _compact(local.list_config_keys(category))

    @tool()
    def describe_config_key(
        path: Annotated[str, Field(description="Dotted key path, e.g. attention_checks.frequency")],
    ) -> str:
        return _compact(local.describe_config_key(path))

    @tool()
    def get_config_schema(
        key: Annotated[Optional[str], Field(description=(
            "Dotted key path, e.g. attention_checks or item_properties.id_key"
        ))] = None,
        full: Annotated[bool, Field(description=(
            "Return the whole schema. Ignored when key is given."
        ))] = False,
    ) -> str:
        if key:
            return _compact(local.get_config_schema(key))
        if full:
            return _compact(local.get_config_schema())
        return _compact(local.config_schema_overview())

    # -------------------------------------------------------------- examples --

    @tool()
    def list_examples(
        annotation_type: Annotated[Optional[str], Field(
            description="Only examples with a scheme of this type, e.g. likert")] = None,
        display_type: Annotated[Optional[str], Field(
            description="Only examples with an instance_display field of this type")] = None,
        category: Annotated[Optional[str], Field(description=(
            "The examples/ subdirectory: classification, span, image, audio, "
            "video, advanced, ..."
        ))] = None,
        config_key: Annotated[Optional[str], Field(
            description=("Only examples that set this key. A dotted key is "
                         "matched by its top-level part"))] = None,
        query: Annotated[Optional[str], Field(description=(
            "Substring, without case, of the directory, task name, "
            "description or annotation types"
        ))] = None,
        limit: Annotated[int, Field(description="Most results to return")] = 20,
    ) -> str:
        return _compact(local.list_examples(
            annotation_type=annotation_type,
            display_type=display_type,
            category=category,
            config_key=config_key,
            query=query,
            limit=limit,
        ))

    @tool()
    def get_example(
        name: Annotated[str, Field(description="The `name` from list_examples, e.g. classification/likert")],
    ) -> str:
        return _compact(local.get_example(name))

    # ------------------------------------------------------------ validation --

    if filesystem:
        @tool()
        def validate_config(
            path: Annotated[Optional[str], Field(
                description="Config path, relative to the server root")] = None,
            yaml_text: Annotated[Optional[str], Field(
                description="The config itself, instead of a path")] = None,
        ) -> str:
            if path:
                resolved = _resolve(root_dir, path)
                if resolved is None:
                    return _compact(_outside(path))
                return _compact(local.validate_config(path=resolved))
            return _compact(local.validate_config(yaml_text=yaml_text))
    else:
        @tool()
        def validate_config(
            yaml_text: Annotated[str, Field(description=(
                "The config itself. This server runs beside a live study and "
                "does not read paths from its disk."))],
        ) -> str:
            return _compact(local.validate_config(yaml_text=yaml_text, sealed=True))

    if filesystem:
        @tool()
        def validate_data(
            path: Annotated[str, Field(
                description="Config path, relative to the server root")],
            sample: Annotated[int, Field(description=(
                "How many problem rows to quote per kind of problem"))] = 5,
        ) -> str:
            resolved = _resolve(root_dir, path)
            if resolved is None:
                return _compact(_outside(path))
            return _compact(local.validate_data(resolved, sample=sample, root=root_dir))

        @tool()
        def preview_config(
            path: Annotated[str, Field(description="Config path, relative to the server root")],
        ) -> str:
            resolved = _resolve(root_dir, path)
            if resolved is None:
                return _compact(_outside(path))
            return _compact(local.preview_config(resolved))

        @tool(read_only=False)
        async def render_task_screenshot(
            path: Annotated[str, Field(description="Config path, relative to the server root")],
            ctx: Context,
            phase: Annotated[str, Field(description=(
                "The page to show: consent, instructions, training, annotation "
                "or poststudy"
            ))] = "annotation",
            instance_id: Annotated[Optional[str], Field(description=(
                "Show this item on the annotation page instead of the first "
                "one assigned"))] = None,
            width: Annotated[int, Field(description="Viewport width in pixels")] = 1280,
            height: Annotated[int, Field(description="Viewport height in pixels")] = 900,
        ) -> List[Any]:
            import anyio

            from mcp.server.mcpserver import Image

            from potato.preview_render import capture_task, playwright_available

            resolved = _resolve(root_dir, path)
            if resolved is None:
                return [_json_block(_outside(path))]

            if not playwright_available():
                return [_json_block({
                    "error": "Playwright is not installed, so no screenshot is possible.",
                    "install": (
                        "pip install 'potato-annotation[preview]' && "
                        "playwright install chromium"
                    ),
                })]

            # Booting a task takes several seconds. Say so, for clients that
            # show progress, rather than sitting silent.
            await _progress(ctx, 0, 2, "Booting the task")
            # A scratch directory, not the user's --root: a capture that
            # failed after writing left .potato-preview.png behind there.
            import shutil
            import tempfile

            scratch = tempfile.mkdtemp(prefix="potato-preview-")
            out_path = os.path.join(scratch, "preview.png")
            try:
                result = await anyio.to_thread.run_sync(lambda: capture_task(
                    resolved, phase=phase, out_path=out_path, width=width,
                    height=height, instance_id=instance_id))
                png = None
                if result.png_path and os.path.isfile(result.png_path):
                    with open(result.png_path, "rb") as f:
                        png = f.read()
            finally:
                shutil.rmtree(scratch, ignore_errors=True)
            await _progress(ctx, 2, 2, "Captured")

            blocks: List[Any] = [_json_block({
                "ok": result.ok,
                "clean": result.clean,
                "summary": result.summary(),
                "console_errors": result.console_errors,
                "page_errors": result.page_errors,
                "http_errors": result.http_errors,
                "message": result.message,
            })]

            if png is not None:
                blocks.append(Image(data=png, format="png"))
            return blocks

    # ------------------------------------------------------------- resources --

    @mcp_server.resource("potato://config-schema", mime_type="application/json")
    def config_schema_resource() -> str:
        """The config JSON Schema."""
        import json

        return json.dumps(local.get_config_schema(), indent=2)

    @mcp_server.resource("potato://annotation-types", mime_type="application/json")
    def annotation_types_resource() -> str:
        """Every annotation type with its fields and a worked example."""
        import json

        return json.dumps(
            [local.describe_annotation_type(t["name"])
             for t in local.list_annotation_types()],
            indent=2,
        )

    @mcp_server.resource("potato://annotation-types/{name}",
                         mime_type="application/json")
    def annotation_type_resource(name: str) -> str:
        """One annotation type: its fields and a worked example."""
        return _compact(local.describe_annotation_type(name))

    @mcp_server.resource("potato://examples", mime_type="application/json")
    def examples_resource() -> str:
        """The catalog of shipped example projects."""
        import json

        from potato.server_utils.examples_manifest import load_manifest

        return json.dumps(load_manifest() or {}, indent=2)

    @mcp_server.resource("potato://examples/{category}/{slug}",
                         mime_type="application/json")
    def example_resource(category: str, slug: str) -> str:
        """One shipped example's catalog entry and config text."""
        return _compact(local.get_example(f"{category}/{slug}"))

    @mcp_server.resource("potato://guide", mime_type="text/plain")
    def guide_resource() -> str:
        """How to author a Potato task."""
        return INSTRUCTIONS

    # ---------------------------------------------------------------- prompt --

    @mcp_server.prompt(name="author_potato_task")
    def author_potato_task(description: str) -> str:
        """Author a new Potato annotation task from a plain-English description."""
        return (
            f"Build a Potato annotation task for this: {description}\n\n"
            f"{INSTRUCTIONS}\n"
            "Work through the loop above in order. Do not hand back a config "
            "you have not run potato__validate_config on, and prefer starting "
            "from an example over writing schemes from scratch."
        )


async def _progress(ctx, done: float, total: float, message: str) -> None:
    """Report progress where the client asked for it; never fail the tool."""
    try:
        await ctx.report_progress(done, total, message)
    except Exception:  # noqa: BLE001 - progress is a courtesy
        pass


def _json_block(payload: Dict[str, Any]):
    """Wrap a dict as MCP text content."""
    import json

    from mcp.types import TextContent

    return TextContent(type="text", text=json.dumps(payload, separators=(",", ":")))
