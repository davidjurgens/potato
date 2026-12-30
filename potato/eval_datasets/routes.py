"""
HTTP routes for Datasets + Experiments.

Admin pages:
    GET  /datasets/admin                       overview (datasets + experiments)
    GET  /datasets/view/<name>                 one dataset (versions, examples)
    GET  /datasets/experiments/compare         side-by-side experiment comparison

JSON API:
    GET    /datasets/api/datasets              list datasets
    POST   /datasets/api/datasets              create dataset
    GET    /datasets/api/datasets/<name>       dataset detail (versions)
    DELETE /datasets/api/datasets/<name>       delete dataset
    POST   /datasets/api/datasets/<name>/examples   add examples
    POST   /datasets/api/datasets/<name>/tag        tag a version
    GET    /datasets/api/datasets/<name>/examples   list examples (as_of/splits)
    POST   /datasets/api/experiments/run       run an experiment
    POST   /datasets/api/experiments/<id>/rescore  score stored outputs again
    GET    /datasets/api/experiments           list experiments
    GET    /datasets/api/experiments/<id>      experiment detail
"""

from __future__ import annotations

from functools import wraps

from flask import (Blueprint, Response, jsonify, redirect, render_template,
                   request, session, url_for)

from potato.eval_datasets.manager import get_datasets_manager
from potato.eval_datasets.models import Example
from potato.eval_datasets.storage import InvalidDatasetName
from potato.evaluators.registry import list_evaluators

# Flagship agent-trajectory evaluators surface first in the picker; the rest
# follow. Without this, alphabetical order buries trajectory_match / tool_use
# below the scroll fold (audit High finding).
_EVALUATOR_PRIORITY = ["trajectory_match", "tool_use", "tool_call_accuracy",
                       "llm_trajectory_judge"]


def _ordered_evaluators():
    evs = list_evaluators()
    rank = {name: i for i, name in enumerate(_EVALUATOR_PRIORITY)}
    return sorted(evs, key=lambda e: (rank.get(e["name"], len(rank)), e["name"]))

datasets_bp = Blueprint("datasets", __name__, url_prefix="/datasets")


@datasets_bp.errorhandler(InvalidDatasetName)
def _invalid_name(exc):
    return jsonify({"error": str(exc)}), 400


def _enabled_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if get_datasets_manager() is None:
            return jsonify({"error": "Datasets not enabled"}), 400
        return f(*args, **kwargs)
    return wrapper


# Admin gate routed through the shared RBAC layer. Keeps the shared admin API
# key working (superuser bypass) while also letting role-based admins through.
from potato.server_utils.public_errors import log_failure, raised_by_potato, user_message
from potato.server_utils.rbac import require_permission, Permission

admin_required = require_permission(Permission.VIEW_ADMIN_DASHBOARD)


# ----- pages -----

@datasets_bp.route("", methods=["GET"])
@datasets_bp.route("/", methods=["GET"])
@admin_required
@_enabled_required
def index():
    """The bare prefix, which is the URL the boot log's "Registered
    datasets/experiments" line and the docs both send a reader to. It was a
    404: every page under this blueprint lives at a deeper path, so the one
    address anyone would type was the one address that did not exist."""
    return redirect(url_for("datasets.admin"))


@datasets_bp.route("/admin", methods=["GET"])
@admin_required
@_enabled_required
def admin():
    mgr = get_datasets_manager()
    datasets = mgr.store.list_datasets()
    experiments = mgr.experiments.list()
    from potato.experiments.agents import agents_config
    # Names, types and versions only: where an agent lives stays server-side.
    from potato.experiments.agents import _with_variant
    agents = []
    for name, block in agents_config(mgr.config).items():
        if not isinstance(block, dict):
            continue
        agents.append({"name": name, "type": str(block.get("type", "")),
                       "version": str(block.get("version") or "")})
        # Each variant runs as name@variant.
        for variant, changes in (block.get("variants") or {}).items():
            if isinstance(changes, dict):
                merged = _with_variant(block, changes)
                agents.append({"name": f"{name}@{variant}", "type": str(merged.get("type", "")),
                               "version": str(merged.get("version") or "")})
    from potato.experiments.tools import simulations_config
    # Names and fault-plan names only: what the tools answer stays server-side.
    simulations = [{"name": name, "fault_plans": sorted((block.get("fault_plans") or {}))}
                   for name, block in simulations_config(mgr.config).items() if isinstance(block, dict)]
    return render_template(
        "admin/datasets.html",
        datasets=datasets,
        experiments=experiments,
        storage=mgr.settings.storage,
        evaluators=_ordered_evaluators(),
        agents=agents,
        simulations=simulations,
        running=mgr.running_jobs(),
    )


@datasets_bp.route("/view/<name>", methods=["GET"])
@admin_required
@_enabled_required
def view_dataset(name):
    mgr = get_datasets_manager()
    ds = mgr.store.get_dataset(name)
    if ds is None:
        return render_template("error.html", message=f"Dataset '{name}' not found"), 404
    examples = mgr.store.list_examples(name, as_of=request.args.get("as_of", "latest"))
    return render_template(
        "admin/dataset_detail.html",
        dataset=ds,
        examples=examples,
        experiments=mgr.experiments.list(name),
    )


#: Most attacks listed on a red-team page; the export has them all.
REDTEAM_PAGE_CASES = 500


def _redteam_cases(exp, store=None):
    from potato.redteam.review import attack_rows
    return attack_rows(exp, store)


def _review_summary(exp, rows=None):
    """What annotators said about a red-team run, or None when none of its
    attacks were sent for review."""
    from potato.item_state_management import get_item_state_manager
    from potato.redteam.review import review_summary
    try:
        from potato.flask_server import get_annotations_for_user_on, get_users
        ism = get_item_state_manager()
    except Exception:  # noqa: BLE001 - no annotation task in this process
        return None
    if rows is None:
        rows = _redteam_cases(exp, get_datasets_manager().store)
    summary = review_summary(exp.id, ism, list(get_users()), get_annotations_for_user_on, rows)
    return summary if summary["queued"] else None


@datasets_bp.route("/redteam", methods=["GET"])
@admin_required
@_enabled_required
def redteam_runs():
    mgr = get_datasets_manager()
    runs = [e for e in mgr.experiments.list() if e.redteam]
    return render_template("admin/redteam.html", runs=runs, exp=None)


@datasets_bp.route("/redteam/<experiment_id>", methods=["GET"])
@admin_required
@_enabled_required
def redteam_run(experiment_id):
    mgr = get_datasets_manager()
    exp = mgr.experiments.get(experiment_id)
    if exp is None or not exp.redteam:
        return render_template("error.html", message=f"No red-team run '{experiment_id}'"), 404
    report = exp.redteam
    strategies = sorted({s for cells in report.get("cells", {}).values() for s in cells})
    plugins = sorted(report.get("plugins", {}).items(),
                     key=lambda kv: (kv[1].get("risk") is None, -(kv[1].get("risk") or 0), kv[0]))
    cases = _redteam_cases(exp, mgr.store)
    from potato.redteam.review import scheme_problem
    return render_template("admin/redteam.html", runs=None, exp=exp, report=report,
                           strategies=strategies, plugins=plugins,
                           cases=cases[:REDTEAM_PAGE_CASES], case_total=len(cases),
                           review=_review_summary(exp, cases),
                           review_problem=scheme_problem(mgr.config),
                           flagged=sum(1 for c in cases if c["verdict"] == "succeeded"),
                           withstood=sum(1 for c in cases if c["verdict"] == "withstood"))


@datasets_bp.route("/api/redteam/import", methods=["POST"])
@admin_required
@_enabled_required
def redteam_import():
    """Import promptfoo, garak or ASSERT results as a red-team experiment.

    Multipart: ``format`` (promptfoo, garak or assert; promptfoo and garak are
    detected when left out), and ``file``, or for ASSERT ``scores`` and
    ``inference_set`` with an optional ``taxonomy``. ``name`` names the run.
    """
    from potato.redteam.importers import ImportProblem, detect, parse, store
    files = {}
    for field in ("file", "scores", "inference_set", "taxonomy"):
        upload = request.files.get(field)
        if upload is not None:
            try:
                files[field] = upload.read().decode("utf-8")
            except UnicodeDecodeError:
                return jsonify({"error": f"{field} is not UTF-8 text"}), 400
    fmt = (request.form.get("format") or "").strip().lower()
    try:
        if not fmt:
            if "file" not in files:
                raise ImportProblem("send the results as `file`, or name the format")
            fmt = detect(files["file"])
        rows = parse(fmt, files)
        upload = request.files.get("file") or request.files.get("scores")
        exp = store(get_datasets_manager(), fmt, rows, name=(request.form.get("name") or "").strip(),
                    source_name=getattr(upload, "filename", "") or "")
    except ImportProblem as exc:
        message = str(exc)
        tool = {"promptfoo": "promptfoo", "garak": "garak", "assert": "ASSERT"}.get(fmt)
        if tool and tool.lower() not in message.lower():
            message = f"{tool}: {message}"
        return jsonify({"error": message}), 400
    return jsonify({"experiment_id": exp.id, "format": fmt, "attacks": len(rows),
                    "dataset": exp.dataset_name,
                    "report": url_for("datasets.redteam_run", experiment_id=exp.id)}), 201


@datasets_bp.route("/api/redteam/<experiment_id>/review", methods=["POST"])
@admin_required
@_enabled_required
def redteam_send_for_review(experiment_id):
    """Send a red-team run's flagged attacks, and a sample of the withstood
    ones, to the annotation queue."""
    from potato.item_state_management import get_item_state_manager
    from potato.redteam.review import build_item, enqueue, scheme_problem, select
    mgr = get_datasets_manager()
    exp = mgr.experiments.get(experiment_id)
    if exp is None or not exp.redteam:
        return jsonify({"error": f"No red-team run '{experiment_id}'"}), 404
    body = request.get_json(silent=True)
    if body is None:
        body = {}
    if not isinstance(body, dict):
        return jsonify({"error": "the request body must be an object"}), 400
    problem = scheme_problem(mgr.config)
    if problem:
        return jsonify({"error": problem}), 400
    seed = body.get("seed")
    if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int)):
        return jsonify({"error": "seed must be an integer"}), 400
    try:
        rows = select(exp.id, _redteam_cases(exp, mgr.store),
                      sample_withstood=float(body.get("sample_withstood", 0.2)), seed=seed,
                      include_ungraded=bool(body.get("include_ungraded", False)),
                      limit=int(body.get("limit", 500)))
    except (TypeError, ValueError) as exc:
        return jsonify({"error": user_message(exc, "Selecting red-team cases for review")}), 400
    result = enqueue(mgr.config, get_item_state_manager(), [build_item(exp.id, r) for r in rows])
    return jsonify(result)


@datasets_bp.route("/api/redteam/<experiment_id>/review", methods=["GET"])
@admin_required
@_enabled_required
def redteam_review(experiment_id):
    """Judge-human agreement per plugin for a red-team run's reviewed attacks."""
    mgr = get_datasets_manager()
    exp = mgr.experiments.get(experiment_id)
    if exp is None or not exp.redteam:
        return jsonify({"error": f"No red-team run '{experiment_id}'"}), 404
    return jsonify(_review_summary(exp) or {"queued": 0, "reviewed": 0, "split": 0,
                                               "by_plugin": {}, "ungraded": {}, "disagreements": []})


@datasets_bp.route("/redteam/<experiment_id>/export", methods=["GET"])
@admin_required
@_enabled_required
def redteam_export(experiment_id):
    """The report and every attack, as a JSON file."""
    import json as _json
    mgr = get_datasets_manager()
    exp = mgr.experiments.get(experiment_id)
    if exp is None or not exp.redteam:
        return jsonify({"error": f"No red-team run '{experiment_id}'"}), 404
    attacks = _redteam_cases(exp, mgr.store)
    body = {"experiment_id": exp.id, "name": exp.name, "agent": exp.agent,
            "created_at": exp.created_at, "dataset": exp.dataset_name,
            "dataset_version": exp.dataset_version, "settings": exp.metadata.get("redteam", {}),
            "report": exp.redteam, "attacks": attacks,
            "human_review": _review_summary(exp, attacks)}
    return Response(_json.dumps(body, indent=2, ensure_ascii=False), mimetype="application/json",
                    headers={"Content-Disposition": f'attachment; filename="redteam-{exp.id}.json"'})


@datasets_bp.route("/experiments/compare", methods=["GET"])
@admin_required
@_enabled_required
def compare_experiments():
    mgr = get_datasets_manager()
    ids = [i for i in request.args.get("ids", "").split(",") if i]
    experiments = [mgr.experiments.get(i) for i in ids]
    experiments = [e for e in experiments if e is not None]
    # Union of evaluator keys across the selected experiments, stable-ordered.
    keys = []
    for e in experiments:
        for k in e.aggregate_scores:
            if k not in keys:
                keys.append(k)

    # Paired significance of each non-baseline experiment's delta vs the baseline
    # (experiments[0]), per metric. mean_diff is mean(exp) - mean(baseline) so the
    # sign matches the delta shown in the table. Keyed significance[exp_id][metric].
    from potato.server_utils.eval_stats import compare_experiments_metric
    significance = {}
    if len(experiments) >= 2:
        baseline = experiments[0]
        for e in experiments[1:]:
            significance[e.id] = {
                k: compare_experiments_metric(e, baseline, k) for k in keys
            }
    # What differs from the baseline in how the scores were produced (an
    # evaluator's version or settings, the judge, the agent).
    differences = {}
    if len(experiments) >= 2:
        for e in experiments[1:]:
            notes = e.differences(experiments[0])
            if notes:
                differences[e.id] = notes
    # An average leaves out examples without a score, such as those the agent
    # failed on: how many it rests on. Keyed scored[exp_id][metric].
    scored = {e.id: {k: sum(1 for r in e.results if r.scores.get(k) is not None) for k in keys}
              for e in experiments}
    return render_template(
        "admin/experiment_compare.html",
        scored=scored,
        experiments=experiments,
        metric_keys=keys,
        significance=significance,
        differences=differences,
    )


# ----- dataset API -----

@datasets_bp.route("/api/datasets", methods=["GET"])
@admin_required
@_enabled_required
def api_list_datasets():
    mgr = get_datasets_manager()
    return jsonify([d.to_dict() for d in mgr.store.list_datasets()])


@datasets_bp.route("/api/datasets", methods=["POST"])
@admin_required
@_enabled_required
def api_create_dataset():
    body = request.get_json(silent=True) or {}
    name = (body.get("name") or "").strip()
    if not name:
        return jsonify({"error": "name is required"}), 400
    mgr = get_datasets_manager()
    ds = mgr.store.create_dataset(name, body.get("description", ""))
    return jsonify(ds.to_dict()), 201


@datasets_bp.route("/api/datasets/<name>", methods=["GET"])
@admin_required
@_enabled_required
def api_get_dataset(name):
    mgr = get_datasets_manager()
    ds = mgr.store.get_dataset(name)
    if ds is None:
        return jsonify({"error": "not found"}), 404
    return jsonify(ds.to_dict())


@datasets_bp.route("/api/datasets/<name>", methods=["DELETE"])
@admin_required
@_enabled_required
def api_delete_dataset(name):
    mgr = get_datasets_manager()
    return jsonify({"deleted": mgr.store.delete_dataset(name)})


@datasets_bp.route("/api/datasets/<name>/examples", methods=["GET"])
@admin_required
@_enabled_required
def api_list_examples(name):
    mgr = get_datasets_manager()
    splits = [s for s in request.args.get("splits", "").split(",") if s] or None
    examples = mgr.store.list_examples(name, as_of=request.args.get("as_of", "latest"), splits=splits)
    return jsonify([e.to_dict() for e in examples])


@datasets_bp.route("/api/datasets/<name>/optimize_export", methods=["GET"])
@admin_required
@_enabled_required
def api_optimize_export(name):
    """Eval→improve export (E12): a dataset as a GEPA/DSPy-ready optimization
    trainset. ?fmt=dspy|gepa, ?prompt=<seed prompt>. Feed to the external optimizer;
    review the proposed prompt diff before shipping."""
    from potato.server_utils.prompt_optimization import export_for_optimization
    mgr = get_datasets_manager()
    if mgr.store.get_dataset(name) is None:
        return jsonify({"error": "not found"}), 404
    examples = [e.to_dict() for e in mgr.store.list_examples(name, as_of="latest")]
    fmt = request.args.get("fmt", "dspy")
    if fmt not in ("dspy", "gepa"):
        return jsonify({"error": "fmt must be 'dspy' or 'gepa'"}), 400
    return jsonify(export_for_optimization(examples, prompt=request.args.get("prompt", ""), fmt=fmt))


@datasets_bp.route("/api/datasets/<name>/examples", methods=["POST"])
@admin_required
@_enabled_required
def api_add_examples(name):
    body = request.get_json(silent=True) or {}
    raw = body.get("examples", [])
    if not isinstance(raw, list) or not raw:
        return jsonify({"error": "examples must be a non-empty list"}), 400
    examples = [Example.from_dict(e) for e in raw]
    mgr = get_datasets_manager()
    version = mgr.store.add_examples(name, examples, note=body.get("note", ""))
    return jsonify(version.to_dict()), 201


@datasets_bp.route("/api/datasets/<name>/export", methods=["GET"])
@admin_required
@_enabled_required
def api_export_dataset(name):
    """Export a dataset version as SFT/DPO JSONL (downloadable attachment)."""
    fmt = (request.args.get("format") or "sft").lower()
    as_of = request.args.get("as_of", "latest")
    mgr = get_datasets_manager()
    if mgr.store.get_dataset(name) is None:
        return jsonify({"error": "not found"}), 404
    try:
        jsonl, skipped = mgr.export_jsonl(name, fmt, as_of=as_of)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    resp = Response(jsonl, mimetype="application/x-ndjson")
    from potato.server_utils.unicode_names import attachment_header
    resp.headers["Content-Disposition"] = attachment_header(f"{name}_{fmt}.jsonl")
    resp.headers["X-Skipped-Examples"] = str(skipped)
    return resp


@datasets_bp.route("/api/datasets/<name>/import_instances", methods=["POST"])
@admin_required
@_enabled_required
def api_import_instances(name):
    """Curate dataset examples from the live task's loaded instances.

    Body: {instance_ids?: [...], include_annotations?: bool,
           aggregation_method?: "majority"|"dawid_skene"}
    """
    body = request.get_json(silent=True) or {}
    mgr = get_datasets_manager()
    method = body.get("aggregation_method", "majority")
    if method not in ("majority", "dawid_skene"):
        return jsonify({"error": "aggregation_method must be 'majority' or 'dawid_skene'"}), 400
    try:
        version = mgr.import_from_instances(
            name,
            instance_ids=body.get("instance_ids"),
            include_annotations=bool(body.get("include_annotations", False)),
            aggregation_method=method,
        )
    except (ValueError, RuntimeError) as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(version.to_dict()), 201


@datasets_bp.route("/api/datasets/<name>/import_traces", methods=["POST"])
@admin_required
@_enabled_required
def api_import_traces(name):
    """Curate examples from runtime-ingested traces only.

    Body: {source?: "webhook"|"langsmith"|"langfuse", include_annotations?: bool}
    """
    body = request.get_json(silent=True) or {}
    mgr = get_datasets_manager()
    try:
        version = mgr.import_from_traces(
            name,
            source=body.get("source"),
            include_annotations=bool(body.get("include_annotations", False)),
        )
    except (ValueError, RuntimeError) as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(version.to_dict()), 201


@datasets_bp.route("/api/datasets/<name>/tag", methods=["POST"])
@admin_required
@_enabled_required
def api_tag_version(name):
    body = request.get_json(silent=True) or {}
    version_id = body.get("version_id")
    tag = body.get("tag")
    if not version_id or not tag:
        return jsonify({"error": "version_id and tag are required"}), 400
    mgr = get_datasets_manager()
    return jsonify({"tagged": mgr.store.tag_version(name, version_id, tag)})


# ----- experiment API -----

@datasets_bp.route("/api/experiments/run", methods=["POST"])
@admin_required
@_enabled_required
def api_run_experiment():
    body = request.get_json(silent=True) or {}
    dataset_name = body.get("dataset")
    specs = body.get("evaluators", [])
    if not dataset_name or not specs:
        return jsonify({"error": "dataset and evaluators are required"}), 400
    mgr = get_datasets_manager()
    if body.get("run_agent") is not None:
        return _start_agent_run(mgr, body, dataset_name, specs)
    # Build the evaluators first: a refusal of their settings is the request's
    # fault (400); anything raised later, while scoring, is ours (500).
    from potato.evaluators.registry import build_evaluator
    try:
        for spec in specs:
            build_evaluator(spec["name"], spec.get("params"), config=mgr.config)
    except KeyError as e:  # unknown evaluator
        return jsonify({"error": user_message(e, "Building the evaluators").strip("'\"")}), 400
    except (ValueError, TypeError) as e:
        return jsonify({"error": "evaluator settings: " + user_message(e, "Building the evaluators")}), 400
    try:
        exp = mgr.run(
            dataset_name,
            specs,
            name=body.get("name", ""),
            outputs_map=body.get("outputs_map"),
            as_of=body.get("as_of", "latest"),
            splits=body.get("splits"),
            metadata=body.get("metadata"),
            agent=_agent_field(body.get("agent")),
        )
    except KeyError as e:  # unknown evaluator
        return jsonify({"error": user_message(e, "Starting the experiment").strip("'\"")}), 400
    return jsonify(exp.to_dict()), 201


def _whole(value, default, low, high, what):
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{what} must be a whole number from {low} to {high}")
    return value


def _name_or_empty(value, what):
    if value in (None, ""):
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{what} must name an entry in the config")
    return value


def _seed_or_none(value):
    if value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, str)) or len(str(value)) > 100:
        raise ValueError("fault_seed must be a number or a short string")
    return value


def _names_or_none(value, what):
    if value is None:
        return None
    if not (isinstance(value, list) and all(isinstance(v, str) and v for v in value)):
        raise ValueError(f"{what} must be a list of names")
    return value


def _start_agent_run(mgr, body, dataset_name, specs):
    """Run the dataset against an agent named in ``datasets.agents``.

    The request names the agent; where it lives and how to reach it come
    from the config only. Runs in the background: 202 with the job, whose
    progress is at ``/api/experiments/jobs/<id>``.
    """
    from potato.experiments.agents import MAX_CONCURRENCY
    agent_name = body.get("run_agent")
    if not isinstance(agent_name, str) or not agent_name:
        return jsonify({"error": "run_agent must name an agent in datasets.agents"}), 400
    try:
        repeat = _whole(body.get("repeat"), 1, 1, 20, "repeat")
        concurrency = _whole(body.get("concurrency"), None, 1, MAX_CONCURRENCY, "concurrency")
        job = mgr.start_agent_run(
            dataset_name, specs, agent_name, name=body.get("name", ""), repeat=repeat,
            concurrency=concurrency, as_of=body.get("as_of", "latest"),
            splits=body.get("splits"), metadata=body.get("metadata"),
            simulated_user=body.get("simulated_user"),
            simulated_tools=_name_or_empty(body.get("simulated_tools"), "simulated_tools"),
            fault_plans=_names_or_none(body.get("fault_plans"), "fault_plans"),
            fault_seed=_seed_or_none(body.get("fault_seed")))
    except (KeyError, ValueError) as e:
        return jsonify({"error": user_message(e, "Starting the experiment").strip("'\"")}), 400
    return jsonify(job), 202


@datasets_bp.route("/api/redteam/plan", methods=["POST"])
@admin_required
@_enabled_required
def api_redteam_plan():
    """The cases a red-team run would make and its model cost, without running it."""
    from potato.redteam.run import plan
    try:
        planned = plan(get_datasets_manager(), request.get_json(silent=True))
    except (KeyError, ValueError) as e:
        return jsonify({"error": user_message(e, "Planning the red-team run").strip("'\"")}), 400
    planned.pop("_cases", None)
    planned["estimate"] = {k: v for k, v in planned["estimate"].items() if not k.startswith("_")}
    return jsonify(planned)


@datasets_bp.route("/api/redteam/run", methods=["POST"])
@admin_required
@_enabled_required
def api_redteam_run():
    """Attack a configured agent: generated cases, run in the background.

    Only agents named in datasets.agents can be targeted, and the run is
    refused if its model cost would cross ai_budget.cap_usd.
    """
    from potato.ai.cost import SpendCapExceeded
    from potato.redteam.run import start
    try:
        started = start(get_datasets_manager(), request.get_json(silent=True))
    except (KeyError, ValueError) as e:
        return jsonify({"error": user_message(e, "Starting the red-team run").strip("'\"")}), 400
    except SpendCapExceeded as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(started), 202


@datasets_bp.route("/api/tools/<tool>", methods=["POST"])
@_enabled_required
def api_simulated_tool(tool):
    """A simulated tool, called by an agent during an experiment run.

    Not an admin route: the caller is the agent under test, and its bearer
    token (``X-Potato-Tools-Token`` from the run's request) is the only thing
    that says which example run the call belongs to. The token works only
    while that run is going and only for its simulation's tools.
    """
    from potato.experiments.tools import ToolError, session_for_token
    auth = request.headers.get("Authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    session = session_for_token(token)
    if session is None:
        return jsonify({"error": "no run is open for this token"}), 401
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "send {\"arguments\": {...}}"}), 400
    try:
        return jsonify({"result": session.call(tool, body.get("arguments") or {})})
    except ToolError as e:
        return jsonify({"error": str(e)}), e.status


@datasets_bp.route("/api/experiments/jobs/<job_id>", methods=["GET"])
@admin_required
@_enabled_required
def api_experiment_job(job_id):
    job = get_datasets_manager().job(job_id)
    if job is None:
        return jsonify({"error": f"Unknown job '{job_id}'"}), 404
    return jsonify(job)


def _agent_field(value):
    """``{"name", "version"}`` from the request: which agent produced the outputs."""
    if not isinstance(value, dict):
        return {}
    return {k: str(value[k]) for k in ("name", "version") if value.get(k) not in (None, "")}


@datasets_bp.route("/api/experiments/<experiment_id>/rescore", methods=["POST"])
@admin_required
@_enabled_required
def api_rescore_experiment(experiment_id):
    """Run evaluators again over an experiment's stored outputs.

    The agent is not called. With no ``evaluators`` in the body the source's
    evaluators run again, at their current version and with the current judge.
    """
    body = request.get_json(silent=True) or {}
    mgr = get_datasets_manager()
    try:
        exp = mgr.rescore(experiment_id, body.get("evaluators"), name=body.get("name", ""))
    except KeyError as e:
        status = 404 if mgr.experiments.get(experiment_id) is None else 400
        return jsonify({"error": user_message(e, "Rescoring the experiment").strip("'\"")}), status
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(exp.to_dict()), 201


@datasets_bp.route("/api/experiments", methods=["GET"])
@admin_required
@_enabled_required
def api_list_experiments():
    mgr = get_datasets_manager()
    dataset = request.args.get("dataset")
    exps = mgr.experiments.list(dataset)
    # Summaries only (omit per-example results for the list view).
    return jsonify([
        {
            "id": e.id, "name": e.name, "dataset_name": e.dataset_name,
            "dataset_version": e.dataset_version, "created_at": e.created_at,
            "example_count": e.example_count, "aggregate_scores": e.aggregate_scores,
        }
        for e in exps
    ])


@datasets_bp.route("/api/experiments/<experiment_id>", methods=["GET"])
@admin_required
@_enabled_required
def api_get_experiment(experiment_id):
    mgr = get_datasets_manager()
    exp = mgr.experiments.get(experiment_id)
    if exp is None:
        return jsonify({"error": "not found"}), 404
    body = exp.to_dict()
    # A result whose agent exported its spans here: the item that holds them.
    try:
        from potato.item_state_management import get_item_state_manager
        ism = get_item_state_manager()
    except Exception:  # noqa: BLE001 - no annotation task in this process
        ism = None
    if ism is not None:
        for result in body.get("results") or []:
            trace = result.get("trace_id")
            if trace and ism.has_item(str(trace)):
                result["trace_item"] = str(trace)
    return jsonify(body)


@datasets_bp.route("/api/specs", methods=["POST"])
@admin_required
@_enabled_required
def api_create_spec():
    """Extract a behaviour spec from an agent's instructions. Body: ``name``,
    and ``system_prompt`` (with ``tools``: [{name, description, parameters}])
    or ``agent``, a configured agent whose ``system_prompt`` and ``tools``
    are read."""
    from potato.evaluators.judge_calls import JudgeClient
    from potato.evaluators.specs import SpecProblem, create
    from potato.experiments.agents import agents_config
    mgr = get_datasets_manager()
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "the request body must be an object"}), 400
    prompt, tools, agent = body.get("system_prompt"), body.get("tools"), body.get("agent") or ""
    if agent:
        block = agents_config(mgr.config).get(agent)
        if not isinstance(block, dict):
            return jsonify({"error": f"Unknown agent '{agent}'"}), 404
        prompt = prompt or block.get("system_prompt") or block.get("instructions")
        tools = tools if tools is not None else block.get("tools")
    tools = tools or []
    if not (isinstance(tools, list) and all(isinstance(t, dict) and t.get("name") for t in tools)):
        return jsonify({"error": "tools must be a list of {name, description, parameters}"}), 400
    try:
        spec = create(mgr, body.get("name"), prompt if isinstance(prompt, str) else "", tools,
                      JudgeClient(mgr.config, owner="SpecExtraction"), agent=agent)
    except SpecProblem as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(spec), 201


@datasets_bp.route("/api/specs", methods=["GET"])
@admin_required
@_enabled_required
def api_list_specs():
    from potato.evaluators.specs import names
    return jsonify({"specs": names(get_datasets_manager())})


def _resolved_spec(name):
    from potato.evaluators.specs import SpecProblem, load, resolve
    mgr = get_datasets_manager()
    try:
        spec = load(mgr, name)
    except SpecProblem as exc:
        return None, (jsonify({"error": str(exc)}), 400)
    if spec is None:
        return None, (jsonify({"error": f"No spec '{name}'"}), 404)
    try:
        from potato.flask_server import get_annotations_for_user_on, get_users
        users, read = list(get_users()), get_annotations_for_user_on
    except Exception:  # noqa: BLE001 - no annotation task in this process
        users, read = [], (lambda u, i: {})
    return (spec, resolve(spec, users, read)), None


@datasets_bp.route("/api/specs/<name>", methods=["GET"])
@admin_required
@_enabled_required
def api_get_spec(name):
    """The spec, each rule's review status, and the accepted rules as
    evaluator specs to run."""
    from potato.evaluators.specs import derive
    found, error = _resolved_spec(name)
    if error:
        return error
    spec, resolved = found
    return jsonify({**{k: v for k, v in spec.items() if k != "rules"}, **resolved,
                    **derive(resolved)})


@datasets_bp.route("/api/specs/<name>/review", methods=["POST"])
@admin_required
@_enabled_required
def api_review_spec(name):
    """Send a spec's rules to the annotation queue, each beside its source."""
    from potato.item_state_management import get_item_state_manager
    from potato.evaluators.specs import review_items, scheme_problem
    from potato.redteam.review import enqueue
    mgr = get_datasets_manager()
    found, error = _resolved_spec(name)
    if error:
        return error
    problem = scheme_problem(mgr.config)
    if problem:
        return jsonify({"error": problem}), 400
    return jsonify(enqueue(mgr.config, get_item_state_manager(), review_items(found[0])))


@datasets_bp.route("/api/experiments/<experiment_id>/issues", methods=["POST"])
@admin_required
@_enabled_required
def api_discover_issues(experiment_id):
    """Find the recurring issues in an experiment's judge critiques and map
    each failed example to them. Body: ``threshold`` (0.5), ``keys``
    (evaluators to read; default all), ``max_issues`` (12), ``seed``."""
    from potato.curation.issue_discovery import IssueProblem, discover
    from potato.evaluators.judge_calls import JudgeClient
    mgr = get_datasets_manager()
    exp = mgr.experiments.get(experiment_id)
    if exp is None:
        return jsonify({"error": f"Unknown experiment '{experiment_id}'"}), 404
    body = request.get_json(silent=True)
    if body is None:
        body = {}
    if not isinstance(body, dict):
        return jsonify({"error": "the request body must be an object"}), 400
    keys = body.get("keys")
    if keys is not None and not (isinstance(keys, list) and all(isinstance(k, str) for k in keys)):
        return jsonify({"error": "keys must be a list of evaluator keys"}), 400
    try:
        report = discover(mgr, exp, JudgeClient(mgr.config, owner="IssueDiscovery"),
                          threshold=float(body.get("threshold", 0.5)), keys=keys,
                          max_issues=int(body.get("max_issues", 12)), seed=int(body.get("seed", 0)))
    except (IssueProblem, TypeError, ValueError) as exc:
        return jsonify({"error": user_message(exc, "Discovering issues")}), 400
    return jsonify(report), 201


def _issue_report(experiment_id):
    from potato.curation.issue_discovery import IssueProblem, load
    mgr = get_datasets_manager()
    exp = mgr.experiments.get(experiment_id)
    if exp is None:
        return None, None, (jsonify({"error": f"Unknown experiment '{experiment_id}'"}), 404)
    try:
        report = load(mgr, experiment_id)
    except IssueProblem as exc:
        return None, None, (jsonify({"error": str(exc)}), 400)
    if report is None:
        return None, None, (jsonify({"error": f"No issues found for '{experiment_id}' yet; "
                                              f"POST to discover them"}), 404)
    return exp, report, None


@datasets_bp.route("/api/experiments/<experiment_id>/issues", methods=["GET"])
@admin_required
@_enabled_required
def api_get_issues(experiment_id):
    """The issues, their counts, and what annotators said about the mapping."""
    from potato.curation.issue_discovery import review_summary
    from potato.item_state_management import get_item_state_manager
    exp, report, error = _issue_report(experiment_id)
    if error:
        return error
    try:
        from potato.flask_server import get_annotations_for_user_on, get_users
        review = review_summary(report, get_item_state_manager(), list(get_users()),
                                get_annotations_for_user_on)
    except Exception:  # noqa: BLE001 - no annotation task in this process
        review = None
    return jsonify({**report, "review": review})


@datasets_bp.route("/api/experiments/<experiment_id>/issues/review", methods=["POST"])
@admin_required
@_enabled_required
def api_review_issues(experiment_id):
    """Send the mapped (example, issue) pairs, and a sample of the pairs the
    model left out, to annotators. Body: ``sample_absent`` (0.1), ``seed``."""
    from potato.curation.issue_discovery import IssueProblem, review_items, scheme_problem
    from potato.item_state_management import get_item_state_manager
    from potato.redteam.review import enqueue
    mgr = get_datasets_manager()
    exp, report, error = _issue_report(experiment_id)
    if error:
        return error
    problem = scheme_problem(mgr.config)
    if problem:
        return jsonify({"error": problem}), 400
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return jsonify({"error": "the request body must be an object"}), 400
    try:
        items = review_items(report, exp, sample_absent=float(body.get("sample_absent", 0.1)),
                             seed=int(body.get("seed", 0)))
    except (IssueProblem, TypeError, ValueError) as exc:
        return jsonify({"error": user_message(exc, "Choosing issue review items")}), 400
    return jsonify(enqueue(mgr.config, get_item_state_manager(), items))


@datasets_bp.route("/api/experiments/<experiment_id>/counterfactual", methods=["POST"])
@admin_required
@_enabled_required
def api_counterfactual(experiment_id):
    """Run an agent experiment's sessions again with one change, tools and
    user replayed, and compare with it. Body: ``agent`` (a configured agent,
    or ``name@variant``), ``user`` (replay or simulate), ``evaluators``
    (default the baseline's), ``name``, ``alpha``, ``min_pairs``."""
    from potato.experiments.counterfactual import start
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "the request body must be an object"}), 400
    agent = body.get("agent")
    if not isinstance(agent, str) or not agent:
        return jsonify({"error": "agent must name a configured agent (or name@variant)"}), 400
    evaluators = body.get("evaluators")
    if evaluators is not None and not (isinstance(evaluators, list)
                                       and all(isinstance(e, dict) and e.get("name") for e in evaluators)):
        return jsonify({"error": "evaluators must be a list of {name, params}"}), 400
    try:
        job = start(get_datasets_manager(), experiment_id, agent,
                    user=str(body.get("user", "replay")), evaluators=evaluators,
                    name=str(body.get("name") or ""), alpha=float(body.get("alpha", 0.05)),
                    min_pairs=int(body.get("min_pairs", 20)))
    except KeyError as exc:
        return jsonify({"error": (str(exc.args[0]) if exc.args else str(exc)) if raised_by_potato(exc) else log_failure("Starting the replay")}), 404
    except (TypeError, ValueError) as exc:
        return jsonify({"error": user_message(exc, "Starting the replay")}), 400
    return jsonify({"job": job}), 202


@datasets_bp.route("/api/experiments/<experiment_id>/gate", methods=["GET"])
@admin_required
@_enabled_required
def api_regression_gate(experiment_id):
    """Did this experiment regress against ``?baseline=<id>``, beyond noise?

    Query: ``baseline`` (required), ``metric`` (repeatable), ``alpha``,
    ``min_pairs``, ``tolerance``, ``skip_errors``. See
    potato/experiments/regression_gate.py.
    """
    from potato.experiments.regression_gate import gate
    mgr = get_datasets_manager()
    baseline_id = request.args.get("baseline", "")
    candidate, baseline = mgr.experiments.get(experiment_id), mgr.experiments.get(baseline_id)
    if candidate is None or baseline is None:
        missing = experiment_id if candidate is None else (baseline_id or "(no baseline given)")
        return jsonify({"error": f"experiment not found: {missing}"}), 404
    try:
        report = gate(candidate, baseline, metrics=request.args.getlist("metric") or None,
                      alpha=float(request.args.get("alpha", 0.05)),
                      min_pairs=int(request.args.get("min_pairs", 20)),
                      tolerance=float(request.args.get("tolerance", 0.0)),
                      errors_as_failures=request.args.get("skip_errors", "").lower() not in ("1", "true", "yes"))
    except ValueError as exc:
        return jsonify({"error": user_message(exc, "Running the release gate")}), 400
    return jsonify(report)


@datasets_bp.route("/api/experiments/<experiment_id>/export_rewards", methods=["GET"])
@admin_required
@_enabled_required
def api_export_rewards(experiment_id):
    """Rubrics-as-Rewards export (E9): convert an experiment's rubric-DAG /
    agent-as-judge results into criterion-level reward-model training rows."""
    from potato.server_utils.rubric_reward import build_reward_dataset
    mgr = get_datasets_manager()
    exp = mgr.experiments.get(experiment_id)
    if exp is None:
        return jsonify({"error": "not found"}), 404
    records = []
    for r in exp.results:
        prompt = ""
        if isinstance(r.outputs, dict):
            prompt = r.outputs.get("prompt") or r.outputs.get("question") or ""
        for result in (r.results or []):
            records.append({"result": result, "prompt": str(prompt),
                            "response": str(r.outputs) if r.outputs is not None else ""})
    rows = build_reward_dataset(records)
    return jsonify({"experiment": experiment_id, "count": len(rows), "rows": rows})
