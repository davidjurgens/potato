"""
The live-instance tool registry: what an agent may do to a *running* task.

Every tool declares the permission it needs and whether it is destructive. That
table is the whole authorization model -- one place to read, one place to audit,
rather than scopes bolted onto 400-odd existing routes.

Nothing here is reachable unless an admin writes an `mcp:` block into the task
config naming the tools by hand. There is no default-on set, and a destructive
tool needs a second, separate opt-in on top of the first.

A tool that records annotation work does so as the caller's declared machine
annotator and nobody else. An agent's answer can therefore never be counted as
a person's in agreement, MACE or IRT (see `potato/annotator_origin.py`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from potato.server_utils.rbac import Permission


@dataclass(frozen=True)
class LiveParam:
    """One argument a live tool takes.

    These exist so `potato mcp connect` can publish a real inputSchema. Without
    them every forwarded tool advertised a single opaque `arguments` object, so
    a connected agent was told the tool existed and nothing else -- not the
    argument names, not which were required, not even that top-level arguments
    would be silently dropped. Discovery is the whole point of the surface.

    `type` is a JSON Schema type name; it is also what decides the Python
    annotation the forwarder's signature is built with.
    """

    name: str
    type: str = "string"
    required: bool = False
    description: str = ""
    default: Optional[object] = None

    def to_dict(self) -> dict:
        out = {"name": self.name, "type": self.type,
               "required": self.required, "description": self.description}
        if self.default is not None:
            out["default"] = self.default
        return out


@dataclass(frozen=True)
class LiveTool:
    """One thing an agent can do to a running task.

    Attributes:
        name: What the admin writes in `mcp.tools`. Published to MCP clients
            as ``potato__<name>``.
        summary: One line, shown to the agent.
        permission: RBAC permission the caller's token must carry.
        destructive: Loses or overwrites work. Needs `mcp.destructive` as well,
            and a confirmation at call time.
        handler: Name of the function in `live_handlers` that implements it.
        parameters: What the tool's JSON payload accepts, published to clients.
        read_only: Reads only, although its permission is not the dashboard
            one. Tools that need only VIEW_ADMIN_DASHBOARD are read-only
            without it.
        writes_annotations: Records work as the caller's machine annotator,
            so the credential must be bound to a declared `machine_annotators`
            id. There is no way to record work as a person.
        needs_machine: Acts as the caller's machine annotator without writing
            work (its pages, its next item, a proposal for its item). Not
            listed to a credential with no machine id.
        group: ``annotator`` (an agent doing the task) or ``operator`` (an
            agent running the study). Documentation and manifest grouping.
    """

    name: str
    summary: str
    permission: str
    destructive: bool = False
    handler: str = ""
    parameters: Tuple[LiveParam, ...] = ()
    read_only: bool = False
    writes_annotations: bool = False
    needs_machine: bool = False
    group: str = "operator"


_FORMAT = LiveParam(
    "response_format", "string", False,
    "concise (default) leaves out item data and per-annotator detail; "
    "detailed includes them", "concise")

_ANSWERS_DOC = (
    "{scheme: answer}, shaped as potato__get_task_spec describes per scheme: "
    "a label for radio/select/likert, a list of labels for multiselect, text "
    "for text, a number for number/slider, {row: column} for multirate")

_SPANS_DOC = ("Span objects {schema, label, start, end}; offsets are code "
              "points into the item text get_next_item returned")


_TOOLS: List[LiveTool] = [
    # ---- annotator: an agent doing the task ------------------------------
    LiveTool("get_task_spec", "The questions this task asks and the shape of "
             "an answer to each. Read it before answering anything",
             Permission.ANNOTATE, handler="get_task_spec", read_only=True,
             group="annotator"),
    LiveTool("get_current_page", "Where this machine annotator is in the "
             "study: the consent, instructions, training or survey page in "
             "front of it, with its text and questions, or the annotation phase",
             Permission.ANNOTATE, handler="get_current_page", needs_machine=True, read_only=True,
             writes_annotations=True, group="annotator"),
    LiveTool("submit_page", "Answer the current consent, instructions, "
             "training or survey page and move on, exactly as a person "
             "submitting it would. Training answers are graded",
             Permission.ANNOTATE, handler="submit_page", needs_machine=True,
             writes_annotations=True, group="annotator",
             parameters=(
                 LiveParam("answers", "object", False,
                           _ANSWERS_DOC + ". Omit for a page with no questions"),
                 LiveParam("page", "string", False,
                           "The page name get_current_page returned; refused "
                           "if the machine has moved on since"),
             )),
    LiveTool("get_next_item", "The item this machine annotator should label "
             "next, assigned the way a person's next item is",
             Permission.ANNOTATE, handler="get_next_item", needs_machine=True,
             writes_annotations=True, group="annotator",
             parameters=(
                 LiveParam("skip_current", "boolean", False,
                           "Move past the current item without answering it, "
                           "as Next does in the browser", False),
             )),
    LiveTool("get_annotations", "Stored answers for one item: this machine's "
             "own, or (operators) any annotator's",
             Permission.ANNOTATE, handler="get_annotations", read_only=True,
             group="annotator",
             parameters=(
                 LiveParam("instance_id", "string", True, "The item's id"),
                 LiveParam("annotator", "string", False,
                           "Whose answers. Omit for this machine's own; any "
                           "other needs the view_admin_dashboard permission"),
             )),
    LiveTool("submit_annotation", "Record this machine annotator's answer to "
             "an item it was assigned. Validated against the task's questions",
             Permission.ANNOTATE, handler="submit_annotation",
             writes_annotations=True, group="annotator",
             parameters=(
                 LiveParam("instance_id", "string", False,
                           "The item's id. Required unless `items` is given"),
                 LiveParam("answers", "object", False, _ANSWERS_DOC),
                 LiveParam("spans", "array", False, _SPANS_DOC),
                 LiveParam("nothing_here", "array", False,
                           "Schemes answered \"Nothing to mark here\" "
                           "(those with nothing_here: true in "
                           "potato__get_task_spec). Replaces the item's "
                           "stored list; [] clears it, omit to keep it. "
                           "Marks written for a ticked scheme are its answer; "
                           "the tick stays stored until cleared"),
                 LiveParam("items", "array", False,
                           "Several items at once: [{instance_id, answers, "
                           "spans, nothing_here}], up to 50. All are "
                           "validated before any is written"),
                 LiveParam("dry_run", "boolean", False,
                           "Validate and report what would be written, "
                           "without writing", False),
                 LiveParam("rationale", "string", False,
                           "Why, in a sentence. Kept with the answer in the "
                           "audit log"),
                 LiveParam("review", "object", False,
                           "Set by the review app: {status: confirmed|"
                           "corrected}. The answer stays the machine's"),
             )),
    LiveTool("propose_annotation", "Show a person the machine's proposed "
             "answer in an inline form to confirm or correct before it is "
             "recorded. Falls back to text in clients without app support",
             Permission.ANNOTATE, handler="propose_annotation", needs_machine=True, read_only=True,
             group="annotator",
             parameters=(
                 LiveParam("instance_id", "string", True, "The item's id"),
                 LiveParam("answers", "object", True, _ANSWERS_DOC),
                 LiveParam("rationale", "string", False,
                           "Why, in a sentence, shown to the person"),
             )),

    # ---- operator: read --------------------------------------------------
    LiveTool("get_status", "Task name, item count and annotator count",
             Permission.VIEW_ADMIN_DASHBOARD, handler="get_status"),
    LiveTool("get_progress", "Items, items with an annotation, percent complete, "
             "total annotations and active annotators",
             Permission.VIEW_ADMIN_DASHBOARD, handler="get_progress"),
    LiveTool("list_annotators", "Each annotator's phase, kind (human or "
             "machine) and items assigned and annotated",
             Permission.VIEW_ADMIN_DASHBOARD, handler="list_annotators"),
    LiveTool("search_items", "Find items: unannotated ones, ones annotators "
             "disagree on, ones a given annotator labelled, ones a machine "
             "labelled. Paged",
             Permission.VIEW_ADMIN_DASHBOARD, handler="search_items",
             parameters=(
                 LiveParam("status", "string", False,
                           "any, unannotated, annotated or disagreed", "any"),
                 LiveParam("annotator", "string", False,
                           "Only items this annotator labelled"),
                 LiveParam("has_machine_label", "boolean", False,
                           "true: a machine labelled it; false: no machine did"),
                 LiveParam("query", "string", False,
                           "Substring of the item id or text, without case"),
                 LiveParam("cursor", "string", False,
                           "The next_cursor of the previous page"),
                 LiveParam("limit", "integer", False, "Items per page (max 200)", 50),
                 _FORMAT,
             )),
    LiveTool("get_item", "One item's data and who annotated it, without "
             "their answers",
             Permission.VIEW_ADMIN_DASHBOARD, handler="get_item",
             parameters=(
                 LiveParam("instance_id", "string", True,
                           "The item's id, as it appears in the data file"),
             )),
    LiveTool("get_item_disagreement", "How annotators answered one item, "
             "scheme by scheme, and how far apart they are",
             Permission.VIEW_ADMIN_DASHBOARD, handler="get_item_disagreement",
             parameters=(
                 LiveParam("instance_id", "string", True, "The item's id"),
             )),
    LiveTool("get_agreement", "Agreement per scheme, split by who is being "
             "compared: people with people, machines with people. Needs items "
             "that two or more annotators labelled",
             Permission.VIEW_ADMIN_DASHBOARD, handler="get_agreement"),
    LiveTool("get_annotator_quality", "Per-annotator quality: attention and "
             "gold-standard checks, and MACE competence where enabled",
             Permission.VIEW_ADMIN_DASHBOARD, handler="get_annotator_quality",
             parameters=(_FORMAT,)),
    LiveTool("get_config", "The task's config, with every secret redacted and without the mcp block",
             Permission.VIEW_ADMIN_DASHBOARD, handler="get_config"),
    LiveTool("engine_status", "Labeling engine progress: predictions, requests, "
             "contracts, spend", Permission.VIEW_ADMIN_DASHBOARD, handler="engine_status"),
    LiveTool("engine_requests", "The labeling engine's human requests",
             Permission.VIEW_ADMIN_DASHBOARD, handler="engine_requests",
             parameters=(
                 LiveParam("purpose", "string", False,
                           "calibration, verify, resolve, audit, adjudicate, ...; "
                           "several separated by commas"),
                 LiveParam("status", "string", False,
                           "open, assigned, done, ...; several separated by commas"),
                 LiveParam("limit", "integer", False, "How many to return", 100),
             )),
    LiveTool("engine_scheme_report", "One scheme's labeling-engine report: its "
             "contracts, reliability and drift",
             Permission.VIEW_ADMIN_DASHBOARD, handler="engine_scheme_report",
             parameters=(
                 LiveParam("scheme", "string", True, "The scheme's name"),
             )),
    LiveTool("adjudication_queue", "Items waiting for adjudication, most "
             "contested first",
             Permission.ADJUDICATE, handler="adjudication_queue", read_only=True,
             parameters=(
                 LiveParam("status", "string", False,
                           "pending, in_progress, completed or all", "pending"),
                 LiveParam("limit", "integer", False, "How many to return", 50),
             )),
    LiveTool("adjudication_item", "One item's adjudication view: every "
             "annotator's answer and the agreement on each scheme",
             Permission.ADJUDICATE, handler="adjudication_item", read_only=True,
             parameters=(
                 LiveParam("instance_id", "string", True, "The item's id"),
             )),

    # ---- operator: write -------------------------------------------------
    LiveTool("add_items", "Add new items to the task",
             Permission.MANAGE_ASSIGNMENT, handler="add_items",
             parameters=(
                 LiveParam("items", "array", True,
                           "Item objects, each carrying the task's id_key"),
             )),
    LiveTool("adjudication_submit", "Record the final answer for a contested "
             "item, as this machine. Needs the machine listed in "
             "adjudication.adjudicator_users",
             Permission.ADJUDICATE, handler="adjudication_submit",
             writes_annotations=True,
             parameters=(
                 LiveParam("instance_id", "string", True, "The item's id"),
                 LiveParam("answers", "object", False,
                           _ANSWERS_DOC + ". Required unless nothing_here is given"),
                 LiveParam("nothing_here", "array", False,
                           "Schemes ruled \"Nothing to mark here\" (those "
                           "with nothing_here: true in potato__get_task_spec)"),
                 LiveParam("rationale", "string", False,
                           "Why this answer; stored with the decision"),
                 LiveParam("confidence", "string", False,
                           "low, medium or high", "medium"),
             )),
    LiveTool("engine_run", "Run one labeling-engine planner pass now: label new "
             "items, draw samples, certify, resolve", Permission.MANAGE_ASSIGNMENT,
             handler="engine_run"),
    LiveTool("engine_certify", "Evaluate every labeling-engine contract now",
             Permission.MANAGE_ASSIGNMENT, handler="engine_certify",
             parameters=(
                 LiveParam("retest", "boolean", False,
                           "Also test when only dev labels changed the rule "
                           "(spends a look)", False),
             )),
    LiveTool("engine_certificate", "The labeling engine's quality certificate",
             Permission.EXPORT_DATA, handler="engine_certificate",
             parameters=(
                 LiveParam("format", "string", False, "json, md or html", "json"),
             ),
             # build_certificate(save=False) stores no certificate. Its one
             # write recomputes the human-label spend from the requests
             # already opened, which every engine path does.
             read_only=True),
    LiveTool("assign_items", "Set how many items an annotator may receive",
             Permission.MANAGE_ASSIGNMENT, handler="assign_items",
             parameters=(
                 LiveParam("annotator", "string", True,
                           "The annotator, as list_annotators names them"),
                 LiveParam("max_instances", "integer", True,
                           "New per-user assignment cap"),
             )),
    LiveTool("export_data", "Export annotations in a registered format",
             Permission.EXPORT_DATA, handler="export_data",
             parameters=(
                 LiveParam("format", "string", True,
                           "A registered exporter name, e.g. jsonl or csv"),
                 LiveParam("output", "string", False,
                           "Folder under the study's exports directory"),
                 LiveParam("options", "object", False,
                           "Exporter-specific options"),
             )),

    # ---- destructive ------------------------------------------------------
    # Potato has no supported way to delete an annotator, so there is no
    # reset_user tool. Clearing their annotations item by item is the closest
    # operation the server actually implements.
    LiveTool("delete_annotations", "Clear one annotator's answers to one item",
             Permission.MANAGE_ASSIGNMENT, destructive=True,
             handler="delete_annotations",
             parameters=(
                 LiveParam("annotator", "string", True,
                           "The annotator, as list_annotators names them"),
                 LiveParam("instance_id", "string", True, "The item's id"),
                 LiveParam("confirm", "boolean", False,
                           "true to proceed. Clients that support elicitation "
                           "are asked instead"),
             )),
]

#: Tools that existed under another name. `mcp.tools` naming the old one is
#: refused at boot with the new name, rather than "unknown tool".
RENAMED_TOOLS = {"list_items": "search_items"}

TOOLS: Dict[str, LiveTool] = {tool.name: tool for tool in _TOOLS}

TOOL_NAMES = sorted(TOOLS)

#: The authoring tools `/mcp` can serve beside a study. They describe Potato
#: itself (types, keys, examples) and check YAML the caller sends, sealed from
#: the server's environment and disk; none reads the study. Like the live
#: tools they are off unless named in mcp.tools, and a credential issued with
#: a tool list gets only those it names.
AUTHORING_TOOLS: Dict[str, str] = {
    "list_annotation_types": "List the annotation types Potato supports.",
    "describe_annotation_type": "Describe one annotation type and its keys.",
    "list_display_types": "List the display types for item content.",
    "describe_display_type": "Describe one display type and its keys.",
    "list_plugins": "List installed plugins, or describe one.",
    "list_config_keys": "List config keys, by category.",
    "describe_config_key": "Describe one config key.",
    "get_config_schema": "Read the config JSON Schema.",
    "list_examples": "Search the bundled example projects.",
    "get_example": "Read one example project's config.",
    "validate_config": "Check config YAML the caller sends.",
}

#: Every name mcp.tools and a credential's tool list may contain.
GRANTABLE_TOOL_NAMES = sorted(set(TOOL_NAMES) | set(AUTHORING_TOOLS))
DESTRUCTIVE_TOOL_NAMES = sorted(t.name for t in _TOOLS if t.destructive)
READ_ONLY_TOOL_NAMES = sorted(
    t.name for t in _TOOLS
    if not t.destructive
    and (t.read_only or t.permission == Permission.VIEW_ADMIN_DASHBOARD)
)


def get_tool(name: str) -> Optional[LiveTool]:
    return TOOLS.get(name)


ANNOTATION_WRITING_TOOL_NAMES = sorted(
    t.name for t in _TOOLS if t.writes_annotations)


def describe_tools(enabled: Optional[List[str]] = None) -> List[dict]:
    """The tool table, optionally narrowed to what a task has switched on."""
    names = sorted(enabled) if enabled is not None else TOOL_NAMES
    return [
        {
            "name": tool.name,
            "summary": tool.summary,
            "permission": tool.permission,
            "destructive": tool.destructive,
            "read_only": tool.name in READ_ONLY_TOOL_NAMES,
            "writes_annotations": tool.writes_annotations,
            "group": tool.group,
            "parameters": [p.to_dict() for p in tool.parameters],
        }
        for tool in (TOOLS[n] for n in names if n in TOOLS)
    ]
