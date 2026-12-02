"""
The local half of Potato's MCP surface: everything answerable without a server.

Each function is a thin, JSON-shaped wrapper over machinery that already exists
-- the schema and display registries, `CONFIG_KEY_DOCS`, the packaged JSON
Schema, the examples catalog, `validate_cli`, `preview_cli` and
`preview_render`. Nothing here reimplements validation or rendering, so an agent
asking over MCP and a human running `potato validate` get the same answer from
the same code.

Plain functions rather than decorated MCP tools, so they can be tested and
called directly. `server.py` registers them.

Every function returns a plain dict or list. Errors come back as
`{"error": ...}` rather than as exceptions: a tool call that raises tells the
agent only that something went wrong, while a returned message tells it what to
fix.
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional

# Fields the server writes onto a scheme at render time. They are not config and
# must never appear in an example an agent might copy.
_INTERNAL_SCHEME_FIELDS = {
    "annotation_id", "_allocated_keys", "label2value", "codebook_guidance",
}


# ----------------------------------------------------------------- registries --

def list_annotation_types() -> List[Dict[str, Any]]:
    """Every registered annotation type, with a one-line description.

    The starting point for "what can this thing do".
    """
    from potato.plugins import owner_of
    from potato.server_utils.schemas.registry import schema_registry

    return [
        {
            "name": s["name"],
            "description": s["description"],
            "required_fields": [
                f for f in s["required_fields"] if f not in ("name", "description")
            ],
            "optional_field_count": len(s["optional_fields"]),
            # The plugin that provides the type, or None for a built-in. A
            # config using a plugin type must list that plugin under `plugins:`.
            "plugin": owner_of("schema", s["name"]),
        }
        for s in schema_registry.list_schemas()
    ]


def describe_annotation_type(name: str) -> Dict[str, Any]:
    """Everything needed to write a scheme of this type.

    The worked example is the useful part: it is lifted from the example config
    the docs link to, which CI already proves runs and really uses this type.
    """
    from potato.server_utils.schema_examples import (
        example_scheme_for,
        example_source_for,
    )
    from potato.server_utils.schemas.registry import (
        UNIVERSAL_OPTIONAL_FIELDS,
        UNIVERSAL_REQUIRED_FIELDS,
        schema_registry,
    )

    definition = schema_registry.get(name)
    if definition is None:
        return {
            "error": f"Unknown annotation type: {name!r}",
            "supported_types": schema_registry.get_supported_types(),
        }

    return {
        "name": definition.name,
        "description": definition.description,
        "required_fields": sorted(set(definition.required_fields)),
        "optional_fields": sorted(set(definition.optional_fields)),
        "universal_required_fields": sorted(UNIVERSAL_REQUIRED_FIELDS),
        "universal_optional_fields": sorted(UNIVERSAL_OPTIONAL_FIELDS),
        "supports_keybindings": definition.supports_keybindings,
        # True for the types where several inputs with different label_name
        # values make up one logical answer (radio, likert, confidence).
        "single_select": definition.single_select,
        "example": example_scheme_for(name),
        "example_source": example_source_for(name),
    }


def list_display_types() -> List[Dict[str, Any]]:
    """Every registered `instance_display` field type."""
    from potato.plugins import owner_of
    from potato.server_utils.displays import display_registry

    return [
        {
            "name": d["name"],
            "description": d.get("description", ""),
            "supports_span_target": d.get("supports_span_target", False),
            "plugin": owner_of("display", d["name"]),
        }
        for d in display_registry.list_displays()
    ]


def list_plugins(name: Optional[str] = None) -> List[Dict[str, Any]]:
    """Installed plugins, from package metadata only.

    Nothing is imported: a plugin is Python that runs inside this process, and
    asking what is installed should not run it. A plugin already loaded (by a
    config that lists it) also shows its types. Pass ``name`` to load that one
    plugin and see what it registers, as `potato plugins <name>` does.
    """
    from potato import plugins

    installed = plugins.discover()
    if name is not None and name not in installed:
        return [{"name": name, "error": f"plugin '{name}' is not installed",
                 "installed": sorted(installed)}]
    found = []
    for plugin_name, entry_point in sorted(installed.items()):
        if name is not None and plugin_name != name:
            continue
        package, version = plugins._package_of(entry_point)
        row = {"name": plugin_name, "package": package, "version": version,
               "entry_point": entry_point.value,
               "loaded": plugin_name in plugins.loaded()}
        if name is not None and not row["loaded"]:
            try:
                plugins.load_plugin(plugin_name)
                row["loaded"] = True
            except Exception as exc:  # noqa: BLE001 - report it
                row["error"] = str(exc)
        if row["loaded"]:
            plugin = plugins.loaded()[plugin_name]
            row.update(annotation_types=plugin.schemas, display_types=plugin.displays)
        found.append(row)
    return found


def describe_display_type(name: str) -> Dict[str, Any]:
    """Required and optional keys for one `instance_display` field type."""
    from potato.server_utils.displays import display_registry

    definition = display_registry.get(name)
    if definition is None:
        return {
            "error": f"Unknown display type: {name!r}",
            "supported_types": display_registry.get_supported_types(),
        }

    optional = definition.optional_fields
    return {
        "name": definition.name,
        "description": definition.description,
        "required_fields": sorted(definition.required_fields),
        "optional_fields": sorted(optional) if optional else [],
        "supports_span_target": definition.supports_span_target,
    }


# ---------------------------------------------------------------- config keys --

def list_config_keys(category: Optional[str] = None) -> List[Dict[str, Any]]:
    """Documented top-level config keys, optionally filtered by category.

    The category matches without case, exactly or as a substring, so "auth"
    finds "Authentication / Login". A category that matches nothing returns
    the list of categories: an empty list read as "no such keys".
    """
    from potato.server_utils.config_key_docs import UNSET, iter_key_docs

    top = [(path, doc) for path, doc in iter_key_docs() if "." not in path]
    if category:
        wanted = category.strip().lower()
        categories = sorted({doc.category for _, doc in top})
        matched = ({c for c in categories if c.lower() == wanted}
                   or {c for c in categories if wanted in c.lower()})
        if not matched:
            return [{"error": f"No config key category matches {category!r}",
                     "categories": categories}]
        top = [(path, doc) for path, doc in top if doc.category in matched]

    out = []
    for path, doc in top:
        entry = {
            "key": path,
            "type": doc.type,
            "summary": doc.summary,
            "required": doc.required,
            "category": doc.category,
        }
        if doc.default is not UNSET:
            entry["default"] = doc.default
        out.append(entry)
    return out


def describe_config_key(path: str) -> Dict[str, Any]:
    """One config key by dotted path, e.g. `attention_checks.frequency`.

    Reports sub-keys for a container, and says plainly when a key is recognized
    but not yet documented -- which is different from not existing, and an agent
    should not conclude the second from the first.
    """
    from potato.server_utils.config_key_docs import UNSET, get_key_doc
    from potato.server_utils.config_module import KNOWN_CONFIG_KEYS

    node: Any = KNOWN_CONFIG_KEYS
    for part in path.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, set) and part in node:
            node = None
        else:
            return {
                "error": f"Not a recognized config key: {path!r}",
                "hint": "Use list_config_keys() to see the documented keys.",
            }

    result: Dict[str, Any] = {"key": path, "recognized": True}
    if isinstance(node, dict):
        result["sub_keys"] = sorted(node)
    elif isinstance(node, set):
        result["sub_keys"] = sorted(node)

    doc = get_key_doc(path)
    if doc is None:
        result["documented"] = False
        result["note"] = "The server accepts this key, but it is not documented yet."
        return result

    result.update({
        "documented": True,
        "type": doc.type,
        "summary": doc.summary,
        "required": doc.required,
        "category": doc.category,
    })
    if doc.default is not UNSET:
        result["default"] = doc.default
    if doc.example is not None:
        result["example"] = doc.example
    if doc.see_also:
        result["see_also"] = list(doc.see_also)
    return result


def get_config_schema(key: Optional[str] = None) -> Dict[str, Any]:
    """The config JSON Schema, as published, or one key's part of it.

    `key` is a dotted path, e.g. `attention_checks` or `item_properties.id_key`.
    """
    from potato.server_utils.config_schema import build_config_schema

    schema = build_config_schema()
    if not key:
        return schema
    node = schema
    for part in key.split("."):
        properties = (node.get("properties")
                      or (node.get("items") or {}).get("properties") or {})
        if part not in properties:
            return {"error": f"Not a key in the config schema: {key!r}",
                    "keys_here": sorted(properties)}
        node = properties[part]
    result = {"key": key, "schema": node}
    if not node:
        result["note"] = ("The schema does not constrain this key. For a "
                          "scheme field, describe_annotation_type says more.")
    return result


def config_schema_overview() -> Dict[str, Any]:
    """The schema's top level without the per-key detail.

    The whole schema is too large to request casually: one call would take a
    sizeable share of an agent's context. This names the keys and what is
    required, and says how big the rest is.
    """
    from potato.server_utils.config_schema import build_config_schema

    schema = build_config_schema()
    size = len(json.dumps(schema, separators=(",", ":")))
    return {
        "required": schema.get("required", []),
        "required_one_of": [alt.get("required") for alt in schema.get("anyOf", [])],
        "keys": sorted(schema.get("properties", {})),
        "note": (f"Pass key='attention_checks' (or a dotted path) for one key's "
                 f"schema, or full=true for all of it, about {size // 1000}k "
                 f"characters. For a scheme, describe_annotation_type is shorter."),
    }


# -------------------------------------------------------------------- examples --

def list_examples(
    annotation_type: Optional[str] = None,
    display_type: Optional[str] = None,
    category: Optional[str] = None,
    config_key: Optional[str] = None,
    query: Optional[str] = None,
    limit: int = 20,
) -> Dict[str, Any]:
    """Search the catalog of shipped example projects.

    Filters are AND-ed. Copying a working example beats assembling a config from
    field lists, so this is usually the first thing to reach for.
    """
    from potato.server_utils.examples_manifest import search_examples

    if category:
        category = category.strip().lower()
    # The catalog records top-level keys only, so a dotted key is searched by
    # its first part. Searched whole, `attention_checks.frequency` matched
    # nothing and was reported as set by no example, though one sets it.
    searched_key = config_key.split(".")[0] if config_key else None
    results = search_examples(
        annotation_type=annotation_type,
        display_type=display_type,
        category=category,
        config_key=searched_key,
        query=query,
        limit=limit,
    )
    if not results:
        return {"count": 0, "examples": [],
                **_why_no_examples(annotation_type, display_type, category,
                                   searched_key)}
    note = {}
    if searched_key != config_key:
        note["note"] = (f"These examples set {searched_key!r}. The catalog "
                        f"records top-level keys only; get_example shows "
                        f"whether each sets {config_key!r}.")
    return {
        **note,
        "count": len(results),
        "examples": [
            {
                # `name` is what `get_example` takes, and it is the same value
                # as `dir`. Returning only `dir` cost a caller two round trips:
                # passing it as `dir=` is a schema error and the basename and
                # task_name are both "No example named". Both keys are emitted
                # so the join is copy-paste either way.
                "name": r["dir"],
                "dir": r["dir"],
                "path": r["path"],
                "task_name": r["task_name"],
                "annotation_types": r["annotation_types"],
                "display_types": r["display_types"],
                "config_keys": r["config_keys"],
                "run": r["run"],
            }
            for r in results
        ],
    }


def _why_no_examples(annotation_type, display_type, category,
                     config_key) -> Dict[str, Any]:
    """Name the filter that matched nothing, and what it accepts.

    A bare `count: 0` for `annotation_type="radioo"` read the same as "no
    example uses radio", so a typo ended the search.
    """
    from potato.server_utils.displays import display_registry
    from potato.server_utils.examples_manifest import load_manifest
    from potato.server_utils.schemas.registry import schema_registry

    entries = (load_manifest() or {}).get("examples", [])
    used = lambda field: {v for e in entries for v in e.get(field, [])}  # noqa: E731

    if category and category not in {e["category"] for e in entries}:
        return {"error": f"Unknown example category: {category!r}",
                "categories": sorted({e["category"] for e in entries})}
    checks = (
        ("annotation_type", annotation_type, "annotation_types",
         schema_registry.get_supported_types(), "describe_annotation_type"),
        ("display_type", display_type, "display_types",
         display_registry.get_supported_types(), "describe_display_type"),
    )
    for label, value, field, registered, describer in checks:
        if not value or value in used(field):
            continue
        if value in registered:
            return {"hint": f"No shipped example uses the {label} {value!r}. "
                            f"{describer}({value!r}) shows its fields."}
        return {"error": f"Unknown {label}: {value!r}",
                f"valid_{label}s": sorted(registered)}
    if config_key and config_key not in used("config_keys"):
        from potato.server_utils.config_module import KNOWN_CONFIG_KEYS

        if config_key.split(".")[0] not in KNOWN_CONFIG_KEYS:
            return {"error": f"Not a config key: {config_key!r}",
                    "hint": "list_config_keys() lists the documented keys."}
        return {"hint": f"No shipped example sets {config_key!r}. "
                        f"describe_config_key({config_key!r}) documents it."}
    return {"hint": "Nothing matches every filter together. Try fewer "
                    "filters or a shorter query."}


def get_example(name: Optional[str] = None,
                dir: Optional[str] = None) -> Dict[str, Any]:
    """The full config text of one example, by directory or path.

    Accepts `classification/check-box`, `examples/classification/check-box`, or
    the path to its config.yaml.

    `dir` is accepted as well as `name` because that is the key
    `list_examples` returns each example under, and reaching for it is the
    obvious move.
    """
    from potato.server_utils.examples_manifest import load_manifest

    wanted_name = name or dir
    if not wanted_name:
        return {
            "error": "Pass the example's directory, e.g. "
                     "get_example('classification/check-box').",
            "hint": "Use list_examples() and pass an entry's `name` (or `dir`).",
        }

    manifest = load_manifest()
    if not manifest:
        return {"error": "The examples catalog is unavailable."}

    wanted = wanted_name.rstrip("/")
    candidates = [wanted, f"examples/{wanted}"]
    if wanted.endswith("config.yaml"):
        candidates.append(os.path.dirname(wanted))

    entry = None
    for candidate in candidates:
        for e in manifest["examples"]:
            if e["dir"] == candidate or e["path"] == candidate:
                entry = e
                break
        if entry:
            break
    if entry is None and "/" not in wanted:
        # A bare directory name such as "likert", which is also the catalog
        # entry's own `name`: take it when exactly one example has it.
        matches = [e for e in manifest["examples"]
                   if e["dir"].rsplit("/", 1)[-1] == wanted]
        if len(matches) == 1:
            entry = matches[0]

    if entry is None:
        # Name the shape that works. "No example named 'check-box'" left a
        # caller guessing between the basename, the task_name and the path.
        tail = wanted.rsplit("/", 1)[-1]
        near = [e["dir"] for e in manifest["examples"]
                if tail and tail in e["dir"]][:5]
        return {
            "error": f"No example named {wanted_name!r}",
            "hint": "Pass the `dir` value from list_examples(), which looks "
                    "like 'examples/classification/check-box'.",
            "did_you_mean": near,
        }

    repo_root = os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    config_path = os.path.join(repo_root, entry["path"])
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            config_text = f.read()
    except OSError:
        # Expected from an installed wheel: `examples/` is not packaged, so the
        # catalog knows the example exists but the file is not on disk.
        return {
            **entry,
            "name": entry["dir"],
            "config_text": None,
            "note": (
                "The catalog entry is packaged but the example files are not. "
                "Read it from the repository: "
                f"https://github.com/davidjurgens/potato/blob/master/{entry['path']}"
            ),
        }

    # `name` is the value get_example takes, as in list_examples. The
    # catalog's own `name` is the directory's last part.
    return {**entry, "name": entry["dir"], "config_text": config_text}


# ------------------------------------------------------------------ validation --

#: The largest config the HTTP validator takes. The biggest config in
#: examples/ is a small fraction of this.
MAX_REMOTE_YAML_BYTES = 512 * 1024


def _unsafe_remote_yaml(yaml_text: str) -> Optional[str]:
    """Why `yaml_text` is refused before it is parsed into objects, or None.

    PyYAML keeps an alias pointing at one shared object, but the validator
    walks the tree and rebuilds every alias it meets, so ten aliases nested
    ten deep become ten billion nodes: a few hundred bytes took the study
    server's memory. A Potato config has no need for anchors, and a remote
    caller's config is checked without them.
    """
    import yaml

    if len(yaml_text.encode("utf-8", "replace")) > MAX_REMOTE_YAML_BYTES:
        return (f"The config is over {MAX_REMOTE_YAML_BYTES // 1024} KB. Check a "
                "config that size locally with `potato validate`.")
    # Before any YAML call: PyYAML's scanner costs O(depth) per token, so
    # "[" * 100000 took over a minute of CPU and then hit the recursion limit.
    too_deep = (f"The config nests more than {MAX_REMOTE_YAML_DEPTH} levels deep. "
                "Check it locally with `potato validate`.")
    # A cheap first filter. Any character scan can be fooled (a "]" inside
    # quotes lowers the count), so the parse events below are the real check.
    if _flow_depth(yaml_text) > MAX_REMOTE_YAML_DEPTH:
        return too_deep
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    depth = 0
    try:
        # yaml.parse is a generator: stopping at level 65 means the scanner
        # never holds more than that, so its per-token cost stays bounded.
        for event in yaml.parse(yaml_text, Loader=loader):
            if isinstance(event, (yaml.SequenceStartEvent, yaml.MappingStartEvent)):
                depth += 1
                if depth > MAX_REMOTE_YAML_DEPTH:
                    return too_deep
            elif isinstance(event, (yaml.SequenceEndEvent, yaml.MappingEndEvent)):
                depth -= 1
            if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None):
                return ("YAML anchors and aliases (&name, *name) are not accepted "
                        "here. Write the values out, or check the config locally "
                        "with `potato validate`.")
    except yaml.YAMLError as e:
        return f"YAML parse error: {e}"
    except RecursionError:
        return ("The config nests too deeply to read. Check it locally with "
                "`potato validate`.")
    return None


#: How deep [ ] and { } may nest in a config sent over /mcp. Real configs
#: stay under five.
MAX_REMOTE_YAML_DEPTH = 64


def _flow_depth(text: str) -> int:
    """The deepest [ / { nesting in `text`, counting every bracket.

    Deliberately blind to quotes and comments: whether a quote opens a string
    or a # starts a comment depends on context a character scan gets wrong
    (`a-'b` is a plain scalar, `"x #"` is not a comment), and each mistake
    let a deep flow through uncounted. Counting everything errs toward
    refusing; a real config would need more than 64 unclosed brackets inside
    its strings to be refused.
    """
    depth = deepest = 0
    for c in text:
        if c in "[{":
            depth += 1
            if depth > deepest:
                deepest = depth
        elif c in "]}" and depth:
            depth -= 1
    return deepest


def validate_config(
    path: Optional[str] = None, yaml_text: Optional[str] = None,
    sealed: bool = False,
) -> Dict[str, Any]:
    """Run the server's own validator over a config.

    Give either a path or the YAML text. This is the same code path as
    `potato validate`, so an agent that satisfies it has satisfied the server.
    """
    import tempfile

    from potato.validate_cli import validate_config_file

    if not path and not yaml_text:
        return {"error": "Pass either `path` or `yaml_text`."}

    if sealed:
        # The HTTP surface: the text comes from a remote caller. It is checked
        # alone in an empty directory with the server's environment sealed,
        # so neither a ${VAR} nor a path in it can reach the study's secrets
        # or disk (see validate_cli.validate_config_file).
        import shutil

        if path or not isinstance(yaml_text, str):
            return {"error": "Pass the config as `yaml_text`."}
        refused = _unsafe_remote_yaml(yaml_text)
        if refused:
            return {"ok": False, "config_file": "<yaml_text>", "errors": [refused]}
        scratch = tempfile.mkdtemp(prefix="potato-validate-")
        try:
            temp_path = os.path.join(scratch, "config.yaml")
            with open(temp_path, "w", encoding="utf-8") as f:
                f.write(yaml_text)
            try:
                result = validate_config_file(temp_path, sealed=True).to_dict()
            except RecursionError:
                # Block nesting deep enough to exhaust the stack: a refusal,
                # never a crashed tool call.
                return {"ok": False, "config_file": "<yaml_text>", "errors": [
                    "The config nests too deeply to read. Check it locally with "
                    "`potato validate`."]}
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        result = json.loads(json.dumps(result).replace(
            json.dumps(os.path.realpath(scratch))[1:-1], "<config dir>").replace(
            json.dumps(scratch)[1:-1], "<config dir>"))
        result["config_file"] = "<yaml_text>"
        result["notes"] = list(result.get("notes") or []) + [
            "Checked without the study server's environment or files: "
            "${VAR} references were left as written and data files were "
            "not looked for. Run `potato validate` beside the data for "
            "those checks."]
        return result

    if yaml_text and not path:
        # Written beside the caller's cwd rather than in the system temp dir:
        # `validate_yaml_structure` resolves relative data paths against the
        # config's own directory, and a config in /tmp cannot see them.
        with tempfile.NamedTemporaryFile(
            "w", suffix=".yaml", dir=os.getcwd(), delete=False, encoding="utf-8"
        ) as f:
            f.write(yaml_text)
            temp_path = f.name
        try:
            report = validate_config_file(temp_path)
        finally:
            os.unlink(temp_path)
        result = report.to_dict()
        result["config_file"] = "<yaml_text>"
        return result

    return validate_config_file(path).to_dict()


def preview_config(path: str) -> Dict[str, Any]:
    """What a config declares: schemes, labels, keybindings and conflicts.

    Answers "did I build the form I meant to" without starting a server.
    """
    from potato.preview_cli import (
        detect_keybinding_conflicts,
        generate_preview_json,
        get_annotation_schemes,
        load_config,
        validate_config as _validate,
    )

    if not os.path.isfile(path):
        return {"error": f"Config file not found: {path}"}

    try:
        config = load_config(path)
        issues = _validate(config, path)
        schemes = get_annotation_schemes(config)
        payload = json.loads(generate_preview_json(config, schemes, issues))
        payload["keybinding_conflicts"] = detect_keybinding_conflicts(schemes)
        return payload
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}


# ------------------------------------------------------------------ data check --

_DATA_FORMATS = ("csv", "tsv", "json", "jsonl", "parquet")


def _data_file_candidates(config: Dict[str, Any], config_path: str,
                          name: str) -> List[str]:
    """Where a `data_files` entry may live, most specific first.

    The server reads data paths after `task_dir` has been resolved against the
    config's directory, so a relative entry is tried there, then beside the
    config, then from the working directory.
    """
    if os.path.isabs(name):
        return [name]
    config_dir = os.path.dirname(os.path.abspath(config_path))
    task_dir = config.get("task_dir") or "."
    if not os.path.isabs(task_dir):
        task_dir = os.path.join(config_dir, task_dir)
    return [os.path.normpath(os.path.join(task_dir, name)),
            os.path.normpath(os.path.join(config_dir, name)),
            os.path.abspath(name)]


def _read_rows(path: str, fmt: str, encoding: str) -> List[Any]:
    """Every row of one data file, read the way the server reads it."""
    if fmt in ("json", "jsonl"):
        from potato.data_sources.parsing import parse_json_records, read_text

        raw = read_text(path, encoding)
        if fmt == "json":
            return parse_json_records(raw, path, json_array=True)
        rows: List[Any] = []
        for line_no, line in enumerate(raw.splitlines(), start=1):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as e:
                rows.append({"__unreadable__": f"line {line_no}: {e.msg}"})
        return rows
    if fmt == "parquet":
        import pyarrow.parquet as pq

        return pq.read_table(path).to_pandas().to_dict("records")
    import csv

    with open(path, newline="", encoding=encoding) as f:
        return list(csv.DictReader(f, delimiter="\t" if fmt == "tsv" else ","))


def validate_data(config_path: str, sample: int = 5,
                  root: Optional[str] = None) -> Dict[str, Any]:
    """Check what is inside a config's data files, not only that they exist.

    `validate_config` confirms each file is there. A file can exist and still
    stop the server at boot (a row without the id_key, a duplicate id) or boot
    and show empty pages (no text_key). This reads every row and names the
    problems with a few example rows each.
    """
    import yaml

    if not os.path.isfile(config_path):
        return {"error": f"Config file not found: {config_path}"}
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}
    except (OSError, yaml.YAMLError) as e:
        return {"error": f"Could not read the config: {e}"}
    if not isinstance(config, dict):
        return {"error": "The config is not a YAML mapping."}

    props = config.get("item_properties") or {}
    id_key = props.get("id_key", "id")
    text_key = props.get("text_key", "text")
    entries = list(config.get("data_files") or [])
    if not entries:
        return {"files": [], "note": (
            "This config names no data_files. data_directory and data_sources "
            "are read at boot and not checked here.")}

    sample = max(0, min(int(sample), 50))
    seen_ids: Dict[str, str] = {}
    files: List[Dict[str, Any]] = []
    ok = True
    for entry in entries:
        name = entry.get("path") if isinstance(entry, dict) else entry
        encoding = (entry.get("encoding") if isinstance(entry, dict) else None) or "utf-8"
        report: Dict[str, Any] = {"path": name}
        files.append(report)
        if not name:
            report["error"] = "A data_files entry has no path."
            ok = False
            continue
        fmt = str(name).rsplit(".", 1)[-1].lower()
        if fmt not in _DATA_FORMATS:
            report["error"] = (f"Unsupported format {fmt!r}; the server reads "
                               f"{', '.join(_DATA_FORMATS)}.")
            ok = False
            continue
        candidates = _data_file_candidates(config, config_path, name)
        if root is not None:
            # The server's --root bounds every file it opens, not only the
            # config: a data_files entry is a path the config's author chose,
            # and this tool reports column names and duplicate ids from it.
            real_root = os.path.realpath(root)
            candidates = [p for p in candidates
                          if os.path.realpath(p) == real_root
                          or os.path.realpath(p).startswith(real_root + os.sep)]
        found = next((p for p in candidates if os.path.isfile(p)), None)
        if found is None:
            report["error"] = ("File not found beside task_dir or the config"
                               + (" inside the server root." if root is not None else "."))
            ok = False
            continue
        try:
            rows = _read_rows(found, fmt, encoding)
        except Exception as e:  # noqa: BLE001 - report it, as the server would fail
            report["error"] = f"{type(e).__name__}: {e}"
            ok = False
            continue

        problems: Dict[str, List[Any]] = {
            "unreadable": [], "not_an_object": [], "missing_id": [],
            "empty_id": [], "duplicate_id": [], "missing_text": []}
        fields: Dict[str, int] = {}
        for row_no, row in enumerate(rows, start=1):
            if isinstance(row, dict) and "__unreadable__" in row:
                problems["unreadable"].append(row["__unreadable__"])
                continue
            if not isinstance(row, dict):
                problems["not_an_object"].append(row_no)
                continue
            for key in row:
                fields[key] = fields.get(key, 0) + 1
            if id_key not in row:
                problems["missing_id"].append(row_no)
                continue
            iid = row[id_key]
            if iid is None or str(iid).strip() == "":
                problems["empty_id"].append(row_no)
                continue
            iid = str(iid)
            if iid in seen_ids:
                problems["duplicate_id"].append(
                    {"row": row_no, "id": iid, "first_seen_in": seen_ids[iid]})
            else:
                seen_ids[iid] = name
            if text_key not in row:
                problems["missing_text"].append(row_no)

        # The server refuses to boot on these; a missing text_key only warns.
        fatal = ("unreadable", "not_an_object", "missing_id", "empty_id",
                 "duplicate_id")
        if any(problems[k] for k in fatal):
            ok = False
        report.update({
            "resolved_path": found,
            "rows": len(rows),
            "fields": dict(sorted(fields.items(), key=lambda kv: -kv[1])[:30]),
            "problems": {k: {"count": len(v), "examples": v[:sample]}
                         for k, v in problems.items() if v},
        })

    return {
        "ok": ok,
        "id_key": id_key,
        "text_key": text_key,
        "items": len(seen_ids),
        "files": files,
        "note": ("Rows with missing_text load, but the annotation page shows "
                 "nothing for them. Every other problem stops the server at "
                 "boot."),
    }
