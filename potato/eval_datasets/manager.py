"""
Datasets/Experiments manager (singleton, mirrors the judge_calibration pattern).

Owns the configured dataset + experiment stores and the experiment-id sequence.
Initialized in ``create_app()`` when a ``datasets:`` config block is enabled.
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Any, Dict, List, Optional, Sequence

from potato.eval_datasets.config import DatasetsConfig
from potato.eval_datasets.export import export_examples
from potato.eval_datasets.models import DatasetVersion, Example
from potato.eval_datasets.storage import create_store, DatasetStore

# NOTE: ``potato.experiments`` is imported lazily (inside __init__ / run) to
# avoid a circular import: experiments/__init__ -> runner -> datasets.storage ->
# datasets/__init__ -> manager. Keeping these imports at function scope breaks
# the cycle so either package can be imported first.

logger = logging.getLogger(__name__)


class DatasetsManager:
    def __init__(self, config: Dict[str, Any]):
        self.config = config or {}
        self.settings = DatasetsConfig.from_config(config)
        base_dir = self._resolve_base_dir(config)
        self.store: DatasetStore = create_store(self.settings.storage, base_dir)
        from potato.experiments.storage import create_experiment_store
        self.experiments = create_experiment_store(self.settings.storage, base_dir)
        self._lock = threading.RLock()
        # Background agent runs: job id -> status dict, and the experiment
        # ids they have reserved but not saved yet.
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._reserved: set = set()
        logger.info(
            f"DatasetsManager initialized (storage={self.settings.storage}, base={base_dir})"
        )

    @staticmethod
    def _resolve_base_dir(config: Dict[str, Any]) -> str:
        out_dir = (config or {}).get("output_annotation_dir") or "."
        base = os.path.join(out_dir, "eval_store")
        os.makedirs(base, exist_ok=True)
        return base

    # ----- experiments -----

    def next_experiment_id(self) -> str:
        with self._lock:
            taken = {e.id for e in self.experiments.list()} | self._reserved
            n = len(taken) + 1
            while f"exp-{n:04d}" in taken:
                n += 1
            return f"exp-{n:04d}"

    def reserve_experiment_id(self) -> str:
        """A new experiment id no one else can take until it is released (or
        saved): two writers asking at once would otherwise get the same id,
        and one save would replace the other."""
        with self._lock:
            experiment_id = self.next_experiment_id()
            self._reserved.add(experiment_id)
            return experiment_id

    def release_experiment_id(self, experiment_id: str) -> None:
        with self._lock:
            self._reserved.discard(experiment_id)

    def run(
        self,
        dataset_name: str,
        evaluator_specs: List[Dict[str, Any]],
        *,
        name: str = "",
        outputs_map: Optional[Dict[str, Any]] = None,
        as_of: str = "latest",
        splits: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        agent: Optional[Dict[str, Any]] = None,
        rescored_from: str = "",
        agent_name: str = "",
        repeat: int = 1,
        concurrency: Optional[int] = None,
        on_progress=None,
        experiment_id: str = "",
        simulated_user: Optional[Dict[str, Any]] = None,
        simulated_tools: str = "",
        fault_plan: str = "",
        fault_seed: Any = None,
    ) -> "Experiment":  # noqa: F821 - lazily imported below
        """Run evaluators over a dataset version and save the experiment.

        ``agent_name`` names an agent in ``datasets.agents``; each example's
        outputs then come from calling it (``repeat`` times). Raises KeyError
        for an unknown agent or evaluator.
        """
        agent_target = user = None
        if agent_name:
            from potato.experiments.agents import build_agent
            agent_target = build_agent(agent_name, self.config)
        if isinstance(simulated_user, dict):
            from potato.experiments.agents import build_simulated_user
            user = build_simulated_user(simulated_user, self.config)
        elif simulated_user is not None:
            user = simulated_user  # built already (a counterfactual's recorded user)
        if isinstance(simulated_tools, str):
            simulation = self._simulation(simulated_tools, agent_target) if simulated_tools else None
        else:
            simulation = simulated_tools
        if fault_plan:
            if simulation is None:
                raise ValueError("a fault plan needs simulated_tools")
            simulation = simulation.with_plan(fault_plan)
            name = f"{name} · {fault_plan}" if name else fault_plan
        if fault_seed not in (None, ""):
            if simulation is None:
                raise ValueError("a fault_seed needs simulated_tools")
            simulation = simulation.with_seed(fault_seed)
        reserved = "" if experiment_id else self.reserve_experiment_id()
        try:
            exp = self._run_and_save(dataset_name, evaluator_specs, experiment_id or reserved,
                                     name=name, outputs_map=outputs_map, as_of=as_of,
                                     splits=splits, metadata=metadata, agent=agent,
                                     rescored_from=rescored_from, agent_target=agent_target,
                                     repeat=repeat, concurrency=concurrency,
                                     on_progress=on_progress, user=user, simulation=simulation)
        finally:
            if reserved:
                self.release_experiment_id(reserved)
        return exp

    def _run_and_save(self, dataset_name, evaluator_specs, experiment_id, *, name, outputs_map,
                      as_of, splits, metadata, agent, rescored_from, agent_target, repeat,
                      concurrency, on_progress, user, simulation):
        from potato.experiments.runner import run_experiment
        exp = run_experiment(
            self.store,
            dataset_name,
            evaluator_specs,
            experiment_id=experiment_id,
            name=name,
            outputs_map=outputs_map,
            as_of=as_of,
            splits=splits,
            metadata=metadata,
            evaluator_config=self.config,
            agent=agent,
            rescored_from=rescored_from,
            agent_target=agent_target,
            repeat=repeat,
            concurrency=concurrency,
            on_progress=on_progress,
            simulated_user=user,
            simulated_tools=simulation,
        )
        self.experiments.save(exp)
        return exp

    def _simulation(self, name: str, agent_target):
        """The named tool simulation for a run of ``agent_target``.

        A remote agent reaches the tools over HTTP, so it needs a URL for
        them; a python agent calls them in process and does not."""
        from potato.experiments.tools import build_simulation, tools_url_for
        tools_url = tools_url_for(self.config)
        if agent_target is not None and getattr(agent_target, "kind", "python") != "python" \
                and not tools_url:
            raise ValueError("a remote agent reaches simulated tools over HTTP: set "
                             "datasets.tools_url (or the server's host and port)")
        return build_simulation(name, self.config, tools_url=tools_url,
                                experiments=self.experiments)

    def start_agent_run(self, dataset_name: str, evaluator_specs: List[Dict[str, Any]],
                        agent_name: str, *, name: str = "", repeat: int = 1,
                        concurrency: Optional[int] = None, as_of: str = "latest",
                        splits: Optional[List[str]] = None,
                        metadata: Optional[Dict[str, Any]] = None,
                        if_not_running: bool = False,
                        simulated_user: Optional[Dict[str, Any]] = None,
                        simulated_tools: str = "",
                        fault_plans: Optional[List[str]] = None,
                        fault_seed: Any = None,
                        on_finish=None, on_experiment=None) -> Dict[str, Any]:
        """Run an experiment against a named agent in the background.

        Checks the agent, the evaluators and the dataset first, so a bad
        request fails here (KeyError / ValueError) rather than in the
        thread. Returns the job; ``job(id)`` reports its progress.

        With ``if_not_running``, a job still running this agent on this
        dataset is returned instead (marked ``already_running``) and nothing
        starts; the check and the start happen under one lock, so two
        triggers at once start one run.

        When the tool simulation has ``fault_plans``, the dataset runs once
        per plan (``fault_plans`` picks some; all by default), each as its own
        experiment (``experiment_ids``), so one plan is compared with another
        example by example like any two experiments.
        """
        from potato.evaluators.registry import build_evaluator
        from potato.experiments.agents import build_agent
        target = build_agent(agent_name, self.config)
        plans: List[str] = []
        if simulated_tools:
            simulation = (self._simulation(simulated_tools, target)
                          if isinstance(simulated_tools, str) else simulated_tools)
            available = list(simulation.fault_plans)
            if fault_plans is not None:
                # An empty list: the simulation's own faults only, no plans.
                unknown = [p for p in fault_plans if p not in available]
                if unknown:
                    raise KeyError(f"Unknown fault plan(s) {unknown}; "
                                   f"'{getattr(simulation, 'name', simulated_tools)}' has "
                                   f"{available or 'none'}")
                plans = list(fault_plans)
            else:
                plans = available
        elif fault_plans:
            raise ValueError("fault_plans need simulated_tools")
        if fault_seed not in (None, "") and not simulated_tools:
            raise ValueError("a fault_seed needs simulated_tools")
        if isinstance(simulated_user, dict):
            from potato.experiments.agents import build_simulated_user
            build_simulated_user(simulated_user, self.config)
        for spec in evaluator_specs:
            build_evaluator(spec["name"], spec.get("params"), config=self.config)
        if self.store.get_dataset(dataset_name) is None:
            raise KeyError(f"Unknown dataset '{dataset_name}'")
        if self.store.resolve_version(dataset_name, as_of) is None:
            raise ValueError(f"Dataset '{dataset_name}' has no version '{as_of}'")
        runs = plans or [""]
        with self._lock:
            if if_not_running:
                running = self.running_job(dataset_name, agent_name)
                if running:
                    return {**running, "already_running": True}
            experiment_ids = []
            for _ in runs:
                experiment_ids.append(self.next_experiment_id())
                self._reserved.add(experiment_ids[-1])
            job_id = f"job-{experiment_ids[0]}"
            job = {"id": job_id, "experiment_id": experiment_ids[0],
                   "dataset": dataset_name, "agent": agent_name, "status": "running",
                   "phase": "agent", "done": 0, "total": 0, "error": ""}
            if plans:
                job.update(experiment_ids=list(experiment_ids), fault_plans=list(plans),
                           fault_plan=plans[0], plans_done=0)
            self._jobs[job_id] = job

        def progress(phase, done, total):
            with self._lock:
                job.update(phase=phase, done=done, total=total)

        def work():
            statuses, failed, examples_done = [], 0, 0
            try:
                for plan, experiment_id in zip(runs, experiment_ids):
                    with self._lock:
                        if plan:
                            job.update(fault_plan=plan)
                    exp = self.run(dataset_name, evaluator_specs, name=name, as_of=as_of,
                                   splits=splits, metadata=metadata, agent_name=agent_name,
                                   repeat=repeat, concurrency=concurrency,
                                   on_progress=progress, experiment_id=experiment_id,
                                   simulated_user=simulated_user,
                                   simulated_tools=simulated_tools, fault_plan=plan,
                                   fault_seed=fault_seed)
                    if on_experiment is not None:
                        try:
                            on_experiment(exp)
                        except Exception:
                            logger.exception("Agent run %s: on_experiment failed", job_id)
                    statuses.append(exp.status)
                    failed += exp.run.get("failed_examples", 0)
                    examples_done += exp.example_count
                    with self._lock:
                        self._reserved.discard(experiment_id)
                        if plan:
                            job["plans_done"] += 1
                overall = ("completed" if all(st == "completed" for st in statuses) else
                           "failed" if all(st == "failed" for st in statuses) else "partial")
                with self._lock:
                    job.update(status=overall, phase="done", failed_examples=failed)
            except Exception as e:  # the thread is the only place this surfaces
                logger.exception("Agent run %s failed", job_id)
                with self._lock:
                    job.update(status="error", error=f"{type(e).__name__}: {e}"[:500])
            finally:
                with self._lock:
                    for experiment_id in experiment_ids:
                        self._reserved.discard(experiment_id)
                if on_finish is not None:
                    try:
                        on_finish(examples_done)
                    except Exception:
                        logger.exception("Agent run %s: on_finish failed", job_id)

        threading.Thread(target=work, name=job_id, daemon=True).start()
        return dict(job)

    def running_job(self, dataset_name: str, agent_name: str) -> Optional[Dict[str, Any]]:
        """A job still running this agent on this dataset, if there is one."""
        with self._lock:
            for job in self._jobs.values():
                if job["status"] == "running" and job["dataset"] == dataset_name \
                        and job["agent"] == agent_name:
                    return dict(job)
        return None

    def running_jobs(self) -> List[Dict[str, Any]]:
        """Background runs not finished yet, oldest first."""
        with self._lock:
            return [dict(j) for j in self._jobs.values() if j["status"] == "running"]

    def job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job else None

    @staticmethod
    def recorded_evaluators(source) -> List[Dict[str, Any]]:
        """The evaluator specs an experiment recorded, to run again. ValueError
        when it recorded none, or could not store their settings."""
        recorded = [e for e in source.evaluators if e.get("name")]
        if not recorded:
            raise ValueError(f"Experiment '{source.id}' records no evaluators; "
                             "name the evaluators to run")
        unstored = [e["key"] for e in recorded if e.get("params_stored") is False]
        if unstored:
            raise ValueError(f"Experiment '{source.id}' could not store the settings "
                             f"of {unstored} (not plain JSON); name the evaluators to run")
        return [{"name": e["name"], "key": e.get("key", e["name"]),
                 "params": dict(e.get("params") or {})} for e in recorded]

    def rescore(self, experiment_id: str, evaluator_specs: Optional[List[Dict[str, Any]]] = None,
                *, name: str = "") -> "Experiment":  # noqa: F821
        """Score a finished experiment's stored outputs again, without the agent.

        With no specs, the source's evaluators are rebuilt from its record, so a
        changed judge or evaluator version can be measured against the old run.
        Raises KeyError for an unknown experiment.
        """
        source = self.experiments.get(experiment_id)
        if source is None:
            raise KeyError(f"Unknown experiment '{experiment_id}'")
        if not evaluator_specs:
            evaluator_specs = self.recorded_evaluators(source)
        outputs_map = {r.example_id: r.outputs for r in source.results}
        # A repeated run stored each example's first successful run as its
        # outputs; say which run that was.
        run_used = {r.example_id: next((run.get("run_index") for run in r.runs
                                        if run.get("status") == "ok"), None)
                    for r in source.results if r.runs}
        return self.run(
            source.dataset_name, evaluator_specs,
            name=name or f"{source.name or source.id} (rescored)",
            outputs_map=outputs_map, as_of=source.dataset_version,
            splits=None,
            metadata={**source.metadata, **({"run_index_used": run_used} if run_used else {})},
            agent=dict(source.agent),
            rescored_from=source.id,
        )

    # ----- export -----

    def export_jsonl(self, dataset_name: str, fmt: str, as_of: str = "latest"):
        """Export a dataset version to SFT/DPO JSONL. Returns (jsonl, skipped)."""
        examples = self.store.list_examples(dataset_name, as_of=as_of)
        return export_examples(examples, fmt)

    # ----- curate from the live annotation task -----

    # id prefixes / source markers that identify a runtime-ingested trace
    _TRACE_SOURCES = ("webhook", "langsmith", "langfuse", "otel", "phoenix", "logfire")
    _TRACE_ID_PREFIXES = ("webhook_", "langsmith_", "langfuse_", "phoenix_", "logfire_")

    @staticmethod
    def _item_source(item) -> str:
        data = item.get_data() if hasattr(item, "get_data") else {}
        if isinstance(data, dict):
            src = (data.get("metadata") or {}).get("source")
            if src:
                return str(src)
        return "instances"

    def _is_ingested_trace(self, instance_id: str, item) -> bool:
        if str(instance_id).startswith(self._TRACE_ID_PREFIXES):
            return True
        return self._item_source(item) in self._TRACE_SOURCES

    def _build_examples(self, ism, ids, include_annotations: bool,
                        aggregation_method: str = "majority"):
        """Build Example objects from live instances, optionally with aggregated
        human annotations as reference_outputs.

        aggregation_method: "majority" (per-instance majority vote, default) or
        "dawid_skene" (batch worker-reliability-weighted consensus).
        """
        get_user_annotations = usernames = None
        consensus_refs = consensus_meta = None
        if include_annotations:
            from potato.flask_server import get_annotations_for_user_on, get_users
            get_user_annotations = get_annotations_for_user_on
            usernames = list(get_users())
            if aggregation_method == "dawid_skene":
                from potato.eval_datasets.annotation_aggregation import consensus_reference_outputs
                consensus_refs, consensus_meta = consensus_reference_outputs(
                    [str(i) for i in ids], usernames, get_user_annotations)

        examples = []
        for iid in ids:
            try:
                item = ism.get_item(iid)
            except KeyError:
                continue
            data = item.get_data()
            inputs = data if isinstance(data, dict) else {"text": data}
            meta = {"source": self._item_source(item)}
            reference = None
            if include_annotations and aggregation_method == "dawid_skene":
                reference = (consensus_refs or {}).get(str(iid)) or None
                meta["annotation_aggregation"] = {
                    "method": "dawid_skene",
                    "confidence": (consensus_meta or {}).get("confidence", {}).get(str(iid), {}),
                }
            elif include_annotations:
                from potato.eval_datasets.annotation_aggregation import aggregate_instance_annotations
                reference, agg_meta = aggregate_instance_annotations(
                    str(iid), usernames, get_user_annotations)
                meta["annotation_aggregation"] = agg_meta
            examples.append(Example(id=str(iid), inputs=inputs,
                                    reference_outputs=reference, metadata=meta))
        return examples

    def import_from_instances(self, dataset_name: str, instance_ids=None,
                              include_annotations: bool = False,
                              note: str = "", aggregation_method: str = "majority",
                              split: Optional[str] = None, replace: bool = False,
                              drop_inputs: Sequence[str] = (),
                              schemes: Optional[Sequence[str]] = None) -> DatasetVersion:
        """Curate dataset examples from the live task's loaded instances.

        Each instance's raw data becomes an example's ``inputs`` (the instance id
        becomes the example id). With ``include_annotations`` the aggregated human
        annotation per scheme becomes ``reference_outputs``; ``aggregation_method``
        is ``"majority"`` (per-instance majority vote, default) or ``"dawid_skene"``
        (batch worker-reliability-weighted consensus). Otherwise references are left
        unset (score against ``metadata['outputs']`` / a target, or add later).

        ``split`` sets every example's split. ``replace`` makes the new version
        hold only these examples rather than adding them to the latest one.
        ``drop_inputs`` names item-data fields left out of ``inputs`` (a model's
        prelabels, which an evaluation must not see). ``schemes`` keeps only
        those schemes' ``reference_outputs``.
        """
        from potato.item_state_management import get_item_state_manager
        ism = get_item_state_manager()
        if ism is None:
            raise RuntimeError("No item state manager available")

        ids = instance_ids if instance_ids else ism.get_instance_ids()
        examples = self._build_examples(ism, ids, include_annotations,
                                        aggregation_method=aggregation_method)
        if not examples:
            raise ValueError("No matching instances to import")
        wanted = set(schemes) if schemes is not None else None
        for example in examples:
            if split:
                example.split = split
            if drop_inputs:
                example.inputs = {k: v for k, v in example.inputs.items()
                                  if k not in drop_inputs}
            if wanted is not None and isinstance(example.reference_outputs, dict):
                example.reference_outputs = {
                    k: v for k, v in example.reference_outputs.items()
                    if k in wanted} or None
        self.store.create_dataset(dataset_name)
        write = self.store.replace_examples if replace else self.store.add_examples
        return write(dataset_name, examples,
                     note=note or f"import {len(examples)} instance(s)")

    def import_from_traces(self, dataset_name: str, source: Optional[str] = None,
                           include_annotations: bool = False,
                           note: str = "") -> DatasetVersion:
        """Curate examples from runtime-ingested traces only (webhook / langsmith
        / langfuse / otel), optionally filtered to a single ``source``.
        """
        from potato.item_state_management import get_item_state_manager
        ism = get_item_state_manager()
        if ism is None:
            raise RuntimeError("No item state manager available")

        ids = []
        for iid in ism.get_instance_ids():
            try:
                item = ism.get_item(iid)
            except KeyError:
                continue
            if not self._is_ingested_trace(iid, item):
                continue
            if source and self._item_source(item) != source:
                continue
            ids.append(iid)

        examples = self._build_examples(ism, ids, include_annotations)
        if not examples:
            raise ValueError("No ingested traces to import"
                             + (f" for source '{source}'" if source else ""))
        self.store.create_dataset(dataset_name)
        return self.store.add_examples(
            dataset_name, examples, note=note or f"import {len(examples)} ingested trace(s)")


# ----- singleton -----

_manager: Optional[DatasetsManager] = None


def init_datasets_manager(config: Dict[str, Any]) -> DatasetsManager:
    global _manager
    _manager = DatasetsManager(config)
    return _manager


def get_datasets_manager() -> Optional[DatasetsManager]:
    return _manager


def clear_datasets_manager() -> None:
    global _manager
    _manager = None
