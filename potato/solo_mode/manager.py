"""
Solo Mode Manager

The central SoloModeManager class that orchestrates
all Solo Mode operations including prompt management, LLM labeling,
instance selection, and validation tracking.
"""

from dataclasses import dataclass, field
from datetime import datetime
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Set, Tuple
import json
import logging
import os
import threading
import time

from .config import SoloModeConfig, ModelConfig, parse_solo_mode_config
from .phase_controller import SoloPhase, SoloPhaseController

logger = logging.getLogger(__name__)

# Singleton instance
_SOLO_MODE_MANAGER: Optional['SoloModeManager'] = None
_SOLO_MODE_LOCK = threading.Lock()


# Phases in which the background labelling loop runs.
_LABELING_PHASES = (
    SoloPhase.EDGE_CASE_LABELING, SoloPhase.PROMPT_VALIDATION,
    SoloPhase.PARALLEL_ANNOTATION, SoloPhase.ACTIVE_ANNOTATION,
    SoloPhase.AUTONOMOUS_LABELING,
)


@dataclass
class PromptVersion:
    """A versioned prompt for LLM labeling."""
    version: int
    prompt_text: str
    created_at: datetime
    created_by: str  # 'user', 'llm_synthesis', 'llm_optimization'
    source_description: str = ""
    parent_version: Optional[int] = None
    validation_accuracy: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary."""
        return {
            'version': self.version,
            'prompt_text': self.prompt_text,
            'created_at': self.created_at.isoformat(),
            'created_by': self.created_by,
            'source_description': self.source_description,
            'parent_version': self.parent_version,
            'validation_accuracy': self.validation_accuracy,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'PromptVersion':
        """Deserialize from dictionary."""
        return cls(
            version=data['version'],
            prompt_text=data['prompt_text'],
            created_at=datetime.fromisoformat(data['created_at']),
            created_by=data['created_by'],
            source_description=data.get('source_description', ''),
            parent_version=data.get('parent_version'),
            validation_accuracy=data.get('validation_accuracy'),
        )


@dataclass
class LLMPrediction:
    """Record of an LLM prediction for an instance."""
    instance_id: str
    schema_name: str
    predicted_label: Any
    confidence_score: float
    uncertainty_score: float
    prompt_version: int
    timestamp: datetime = field(default_factory=datetime.now)
    model_name: str = ""
    reasoning: str = ""

    # Human comparison
    human_label: Optional[Any] = None
    agrees_with_human: Optional[bool] = None
    disagreement_resolved: bool = False
    resolution_label: Optional[Any] = None

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary."""
        return {
            'instance_id': self.instance_id,
            'schema_name': self.schema_name,
            'predicted_label': self.predicted_label,
            'confidence_score': self.confidence_score,
            'uncertainty_score': self.uncertainty_score,
            'prompt_version': self.prompt_version,
            'timestamp': self.timestamp.isoformat(),
            'model_name': self.model_name,
            'reasoning': self.reasoning,
            'human_label': self.human_label,
            'agrees_with_human': self.agrees_with_human,
            'disagreement_resolved': self.disagreement_resolved,
            'resolution_label': self.resolution_label,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'LLMPrediction':
        """Deserialize from dictionary."""
        return cls(
            instance_id=data['instance_id'],
            schema_name=data['schema_name'],
            predicted_label=data['predicted_label'],
            confidence_score=data['confidence_score'],
            uncertainty_score=data.get('uncertainty_score', 1.0 - data['confidence_score']),
            prompt_version=data['prompt_version'],
            timestamp=datetime.fromisoformat(data['timestamp']),
            model_name=data.get('model_name', ''),
            reasoning=data.get('reasoning', ''),
            human_label=data.get('human_label'),
            agrees_with_human=data.get('agrees_with_human'),
            disagreement_resolved=data.get('disagreement_resolved', False),
            resolution_label=data.get('resolution_label'),
        )


@dataclass
class AgreementMetrics:
    """Metrics tracking human-LLM agreement."""
    total_compared: int = 0
    agreements: int = 0
    disagreements: int = 0
    agreement_rate: float = 0.0
    # True once a codebook edit has landed that the LLM side of these
    # comparisons hasn't been re-run against yet — i.e. the rate above is
    # accurate to a codebook revision that's no longer current. Cleared
    # once a codebook-driven relabel sweep (manager._run_codebook_agreement_
    # relabel) catches up. UIs should render the rate with a stale marker
    # (e.g. an asterisk) while this is True. See ThresholdConfig.
    # min_codebook_changes_before_relabel for the batching policy that
    # sets/clears this.
    stale: bool = False
    # How many qualifying codebook edits have landed since the last
    # relabel sweep started — i.e. progress toward
    # min_codebook_changes_before_relabel, for a "3rd change will trigger
    # a re-check" style hint in the UI. Sum of stale_parts.values() plus
    # any edits that couldn't be attributed to a specific label (see
    # stale_parts below).
    pending_codebook_changes: int = 0
    # Per-label breakdown of pending_codebook_changes: code/label name ->
    # qualifying edits accumulated since the last sweep scoped to that
    # label (only entries with count > 0). Each label is batched
    # independently — editing "positive" repeatedly doesn't burn down
    # "negative"'s budget — so a relabel sweep only re-checks instances
    # connected to the label(s) that actually changed, not the whole
    # dataset. See SoloModeManager._on_codebook_change.
    stale_parts: Dict[str, int] = field(default_factory=dict)

    def update_rate(self):
        """Update the agreement rate based on current counts."""
        if self.total_compared == 0:
            self.agreement_rate = 0.0
        else:
            self.agreement_rate = self.agreements / self.total_compared

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary."""
        return {
            'total_compared': self.total_compared,
            'agreements': self.agreements,
            'disagreements': self.disagreements,
            'agreement_rate': self.agreement_rate,
            'stale': self.stale,
            'pending_codebook_changes': self.pending_codebook_changes,
            'stale_parts': dict(self.stale_parts),
        }


class SoloModeManager:
    """
    Central manager for Solo Mode operations.

    This class coordinates:
    - Phase transitions and state management
    - Prompt synthesis, versioning, and revision
    - LLM labeling with uncertainty estimation
    - Instance selection for human annotation
    - Human-LLM disagreement tracking
    - Validation metrics and thresholds
    """

    def __init__(self, config: SoloModeConfig, app_config: Dict[str, Any]):
        """
        Initialize the Solo Mode manager.

        Args:
            config: SoloModeConfig instance
            app_config: Full application configuration
        """
        self.config = config
        self.app_config = app_config
        self._lock = threading.RLock()

        # Initialize phase controller
        self.phase_controller = SoloPhaseController(config.state_dir)

        # Prompt management
        self.prompt_versions: List[PromptVersion] = []
        self.current_prompt_version: int = 0
        self.task_description: str = ""

        # LLM predictions
        self.predictions: Dict[str, Dict[str, LLMPrediction]] = {}  # instance_id -> schema -> prediction

        # Instance tracking
        self.human_labeled_ids: Set[str] = set()
        # The human's label value per instance/schema. Kept separately from
        # predictions: a label submitted before the LLM has labeled that
        # instance has no prediction to hang on, and used to be dropped
        # (only the id was kept, nothing was saved to disk, and Back showed
        # the item as unlabeled). {instance_id: {schema_name: label}}
        self.human_label_values: Dict[str, Dict[str, Any]] = {}
        # On-demand labeling (the item the human is looking at): which
        # instances have a call in flight, and whether any does. See
        # get_or_create_llm_suggestion() / _wait_for_on_demand_idle().
        self._on_demand_lock = threading.Lock()
        self._on_demand_inflight: Dict[str, threading.Event] = {}
        self._on_demand_active = 0
        self._on_demand_idle = threading.Event()
        self._on_demand_idle.set()
        # Bumped by full_reset(); a model call that started under an older
        # generation discards its result (see _is_stale_generation).
        self._labeling_generation = 0
        # Human labels still waiting for an LLM prediction to be compared
        # against; set_llm_prediction() compares them as soon as one lands.
        # {instance_id: {schema_name: {label, user_id, suggestion_visible}}}
        self._uncompared_human_labels: Dict[str, Dict[str, Dict[str, Any]]] = {}
        # Which *specific* user labeled which instance. human_labeled_ids
        # above stays a flat union (it drives instance selection — once
        # anyone labels an instance, it leaves the pool for everyone, i.e.
        # a shared work queue) but the union alone can't answer "how much
        # has *this* user personally done," which is what per-user
        # progress displays need. Keyed by username.
        self._labeled_by_user: Dict[str, Set[str]] = {}
        self.llm_labeled_ids: Set[str] = set()
        self.disagreement_ids: Set[str] = set()
        #: _revisit_key()s of disagreements already shown again for re-review.
        self._reviewed_disagreements: Set[str] = set()
        self.validation_sample_ids: Set[str] = set()
        # Subset of validation_sample_ids actually confirmed through the
        # /solo/validation screen (record_validation) — deliberately not
        # human_labeled_ids, which several unrelated flows also write to.
        self.validated_instance_ids: Set[str] = set()

        # Instances a human already labeled under an *older* prompt version
        # and need to relabel under the current one, so the agreement rate
        # reflects the prompt actually in effect rather than a stale mix of
        # versions. Populated by _flag_relabel_after_prompt_change().
        self.pending_relabel_ids: Set[str] = set()
        self.relabel_wave_size: int = 0  # denominator for the progress bar

        # Codebook-driven relabel (annotation phase only): unlike the
        # prompt-version wave above, this doesn't ask the human to
        # re-answer — it re-runs the LLM side only, in the background,
        # and recomputes agreement against the human label already on
        # file, so agreement stays accurate to the current codebook
        # without demanding manual rework for every edit. See
        # _on_codebook_change / _run_codebook_agreement_relabel.
        self.pending_codebook_relabel_ids: Set[str] = set()
        self.codebook_relabel_wave_size: int = 0
        self._codebook_relabel_running: bool = False
        # revision -> {snapshot, agreement_rate, sample_size, compared,
        # agreements, started_at, completed_at}. One entry per codebook
        # revision a relabel sweep has run against — the version history
        # the end-of-annotation gate and the data export both read from.
        self.codebook_version_history: Dict[int, Dict[str, Any]] = {}
        # Per-label (per-part) batching: code/label name -> count of
        # qualifying edits (rename/delete/merge/edit_*) accumulated
        # against that specific label since the last sweep scoped to it.
        # A part-scoped sweep only fires once a label's own count reaches
        # config.thresholds.min_codebook_changes_before_relabel, and only
        # re-checks the already-human-labeled instances whose current LLM
        # prediction is that label — not the whole dataset. Editing
        # "positive" repeatedly doesn't burn down "negative"'s budget or
        # trigger a sweep of instances predicted "negative". See
        # _on_codebook_change / _run_codebook_agreement_relabel.
        self._codebook_part_pending_changes: Dict[str, int] = {}
        # Fallback bucket for a qualifying edit that couldn't be
        # attributed to any specific label — should not happen with
        # today's codebook data model (every prompt-affecting op resolves
        # to at least one code name), kept as a safety net so such an
        # edit still eventually triggers a (full, unscoped) sweep rather
        # than silently never being verified. Reaching threshold here
        # triggers a full sweep and clears every part's counter too,
        # since a full sweep re-verifies everything.
        self._codebook_changes_since_relabel: int = 0
        # Bounded log of completed part-scoped sweeps (revision,
        # label_names swept, compared/agreements/rate) — observability
        # only; unlike codebook_version_history (whole-codebook snapshots
        # the rollback/export flows depend on), a part-scoped sweep never
        # writes there since it never covers the whole codebook.
        self._codebook_part_relabel_log: List[Dict[str, Any]] = []
        # Set once agreement is still below threshold with nothing left
        # for a human to label under normal selection — the annotate()
        # route checks this to gate into the "proceed anyway / use a
        # better past codebook version" choice screen instead of
        # silently stalling. See _check_final_gate().
        self.needs_final_override_choice: bool = False
        self._last_notes_suggest_run: float = 0.0
        self._notes_suggest_since: float = 0.0
        self._NOTES_SUGGEST_MIN_INTERVAL = 300.0  # 5 min between auto passes

        # Edge cases
        self.edge_case_ids: Set[str] = set()
        self.edge_case_labels: Dict[str, Dict[str, Any]] = {}  # instance_id -> schema -> label

        # Cartography: confidence history per instance across prompt versions
        # instance_id -> [(prompt_version, confidence_score), ...]
        self.confidence_history: Dict[str, List[Tuple[int, float]]] = {}

        # Agreement metrics
        self.agreement_metrics = AgreementMetrics()

        # AI endpoints (lazy initialization)
        self._labeling_endpoints: List[Any] = []
        self._revision_endpoints: List[Any] = []
        self._uncertainty_estimator = None

        # Background labeling
        self._labeling_thread: Optional[threading.Thread] = None
        self._stop_labeling = threading.Event()
        self._pause_labeling = threading.Event()

        # Component instances (lazy initialization)
        self._edge_case_synthesizer = None
        self._edge_case_rule_manager = None
        self._contrast_set_generator = None
        self._prompt_manager = None
        self._instance_selector = None
        self._validation_tracker = None
        self._llm_labeling_thread = None
        self._prompt_optimizer = None
        self._confidence_router = None
        self._confusion_analyzer = None
        self._refinement_loop = None
        self._labeling_function_manager = None
        self._disagreement_explorer = None

        # Reannotation tracking (persisted across restarts)
        self._reannotation_counts: Dict[str, int] = {}

        # Background-labeling error tracking (surfaced on the dashboard so a
        # misconfigured/unreachable endpoint is visible instead of looking like
        # "Running / 0 errors" forever).
        self._labeling_error_count: int = 0
        self._last_labeling_error: Optional[str] = None

        # Per-prompt-version agreement tracking
        # Tracks agreement separately for each prompt version so we can
        # measure whether a refinement actually improved accuracy
        self._per_version_agreement: Dict[int, Dict[str, int]] = {}  # version -> {compared, agreements}

        #: Lowest confidence any routing tier gave an item. An escalated item
        #: was hard for the tier below even when the tier that accepted it
        #: reports full confidence, and the curriculum ranks by this.
        self._routing_min_confidence: Dict[str, float] = {}

        # Why background labeling last refused to run (ai_budget.cap_usd)
        self._spend_refusal: Optional[str] = None

        # Gold-set scores per prompt version, and background evaluation jobs
        from .evaluation import JobRegistry
        self._gold_results: Dict[int, Dict[str, Any]] = {}
        self._jobs = JobRegistry()

        # Blind-versus-shown agreement (see anchoring.py)
        from .anchoring import AnchoringTracker
        self.anchoring = AnchoringTracker(
            config.suggestions, salt=str(app_config.get('annotation_task_name', '')))

        # Validated refinement framework state
        self._refinement_consecutive_failures: int = 0
        self._pending_refinements: List[Dict[str, Any]] = []
        self._refinement_log: List[Dict[str, Any]] = []
        self._icl_library = None  # Lazy-init via _get_icl_library()
        # Dedicated endpoint for candidate evaluation at low/zero temperature.
        # Using the labeler endpoint directly would mix prompt quality with
        # sampling variance. Lazy-init via _get_eval_endpoint().
        self._eval_endpoint = None

        # State persistence
        self._state_file = 'solo_mode_state.json'

        # Solo mode operates on a single annotation scheme throughout (labeling,
        # recording, agreement, prediction all key off schemes[0]). Warn loudly
        # if the config defines more than one so the admin knows the extras are
        # ignored rather than silently getting mislabeled data.
        _schemes = app_config.get('annotation_schemes', []) if app_config else []
        if len(_schemes) > 1:
            _first = _schemes[0].get('name', '?')
            _ignored = [s.get('name', '?') for s in _schemes[1:]]
            logger.warning(
                "Solo Mode supports a single annotation scheme; using '%s' and "
                "ignoring %s. Annotations for the ignored scheme(s) will not be "
                "collected.", _first, _ignored
            )

        # Codebook output-change review. When a codebook edit changes
        # what the model is told, we re-label the instances it touched
        # and flag the ones whose label moved (see codebook.review). The
        # baseline revision is set lazily on the first change so the
        # initial config-seed/sync is not treated as an edit to review.
        self._last_review_revision: Optional[int] = None
        self._register_codebook_review_listener()

        logger.info(f"SoloModeManager initialized (enabled={config.enabled})")

    # === Codebook output-change review ===

    def _register_codebook_review_listener(self) -> None:
        """Subscribe to codebook mutations so prompt-affecting edits
        trigger a background re-label + significance check. Best-effort:
        a failure here must never stop solo mode from starting."""
        try:
            from potato.codebook.service import register_change_listener
            register_change_listener(self._on_codebook_change)
        except Exception:
            logger.debug("could not register codebook review listener",
                         exc_info=True)

    def _codebook_ids(self) -> Tuple[str, str]:
        task_dir = self.app_config.get('task_dir', '.')
        project = self.app_config.get('annotation_task_name') or 'default'
        return task_dir, project

    def _recompute_agreement_staleness(self) -> None:
        """Refresh agreement_metrics.stale / pending_codebook_changes /
        stale_parts from the current per-part and fallback pending-change
        counters. Caller holds self._lock."""
        parts = {
            name: count
            for name, count in self._codebook_part_pending_changes.items()
            if count > 0
        }
        total = self._codebook_changes_since_relabel + sum(parts.values())
        self.agreement_metrics.stale = total > 0
        self.agreement_metrics.pending_codebook_changes = total
        self.agreement_metrics.stale_parts = parts

    def _on_codebook_change(self, task_dir: str, project: str) -> None:
        """Codebook change listener. Filters to this project, captures
        the prompt-affecting changes since the last review, and kicks off
        the re-label/compare pass in a daemon thread (never blocks the
        mutation)."""
        try:
            my_td, my_proj = self._codebook_ids()
            import os
            if (project != my_proj
                    or os.path.abspath(task_dir) != os.path.abspath(my_td)):
                return
            from potato.codebook import changelog, current_revision
            cur = current_revision(task_dir, project)
            if self._last_review_revision is None:
                # First observed change: establish the baseline, don't
                # retro-review the seed/sync that populated the codebook.
                self._last_review_revision = cur
                return
            baseline = self._last_review_revision
            self._last_review_revision = cur
            if cur <= baseline:
                return
            changes = changelog.changes_since(task_dir, project, baseline)
            # Ops that change what the model is told about an existing
            # code (and thus can move its instances' labels). recolor /
            # move / create don't alter prompt content for existing
            # instances, so they don't warrant a re-label sweep.
            prompt_ops = {"rename", "delete", "merge", "split"}
            from potato.codebook.codebook import Codebook
            cb = Codebook.load(task_dir, project)
            affected: Dict[str, str] = {}  # code NAME -> latest change_id
            had_qualifying_change = False
            for ch in changes:
                op = ch.get("op") or ""
                if not (op in prompt_ops or op.startswith("edit_")):
                    continue
                had_qualifying_change = True
                names = set()
                # edit_* rows carry the field's old/new *value* (e.g. the
                # definition text), not the code name — so resolve the
                # name from code_id. rename/delete/merge/split DO carry
                # names in old/new_value (and a prediction may still hold
                # the pre-change name), so include those too.
                code = cb.get(ch.get("code_id")) if ch.get("code_id") else None
                if code:
                    names.add(code["name"])
                if op in prompt_ops:
                    for nm in (ch.get("old_value"), ch.get("new_value")):
                        if nm:
                            names.add(str(nm))
                for nm in names:
                    affected[nm] = ch.get("id")
            if not had_qualifying_change:
                # Nothing in this batch changes what the model is told
                # (e.g. recolor/move/create only) — nothing to review or
                # relabel.
                return
            if affected:
                threading.Thread(
                    target=self._run_codebook_review,
                    args=(task_dir, project, affected),
                    name="CodebookReviewThread", daemon=True).start()

            # Separate concern from the review-flag sweep above: while
            # actually annotating, a codebook edit invalidates every
            # already-human-labeled instance's LLM side of the agreement
            # comparison for the label(s) it touched. Re-run the LLM
            # (only) on the instances connected to just those label(s) in
            # the background and recompute agreement against the human
            # label already on file — no human action required, unlike
            # the review-flag worklist above. Not during Edge
            # Cases/Contrast Set Review/Prompt Validation: those phases
            # auto-apply codebook edits by design and are verified via
            # the Prompt Validation screen instead (see contrast_sets.py).
            phase = self.phase_controller.get_current_phase()
            in_annotation_phase = (
                SoloPhase.PARALLEL_ANNOTATION.value
                <= phase.value < SoloPhase.AUTONOMOUS_LABELING.value
            )
            if in_annotation_phase:
                # Batch per label ("part") so an edit to one code doesn't
                # force a re-label of every other code's instances too —
                # `affected` above is exactly the label(s) this batch of
                # edits touches (one for most ops, two for a
                # rename/merge). Each label accumulates its own count and
                # only triggers a sweep of the instances connected to it
                # (current LLM prediction == that label) once its own
                # count reaches min_codebook_changes_before_relabel. A
                # qualifying edit that couldn't be tied to any label (see
                # had_qualifying_change above — shouldn't happen with
                # today's codebook data model) can't be ruled out as
                # unrelated to any part, so it counts against all of them
                # via the fallback bucket and, once that reaches
                # threshold, triggers a full sweep instead.
                threshold = max(
                    1, self.config.thresholds.min_codebook_changes_before_relabel)
                sweep_label_names: Optional[Set[str]] = None
                ready = False
                with self._lock:
                    if affected:
                        ready_parts: Set[str] = set()
                        for name in affected:
                            count = self._codebook_part_pending_changes.get(
                                name, 0) + 1
                            self._codebook_part_pending_changes[name] = count
                            if count >= threshold:
                                ready_parts.add(name)
                        if ready_parts:
                            ready = True
                            sweep_label_names = ready_parts
                    else:
                        self._codebook_changes_since_relabel += 1
                        if self._codebook_changes_since_relabel >= threshold:
                            ready = True
                            sweep_label_names = None  # full sweep
                    self._recompute_agreement_staleness()
                    self._save_state()
                if ready:
                    threading.Thread(
                        target=self._run_codebook_agreement_relabel,
                        args=(task_dir, project, cur),
                        kwargs={'label_names': sweep_label_names},
                        name="CodebookAgreementRelabelThread",
                        daemon=True).start()
        except Exception:
            logger.debug("codebook change review skipped", exc_info=True)

    def _run_codebook_review(
        self, task_dir: str, project: str, affected: Dict[str, str]
    ) -> None:
        """Thread target for the automatic (listener-driven) sweep: only
        the instances whose label used an affected code. Best-effort;
        logs the outcome."""
        result = self._sweep_codebook_review(
            task_dir, project, affected=affected)
        if result.get("flagged"):
            logger.info(
                "Codebook review: flagged %d instance(s) for human review "
                "after a codebook change", result["flagged"])

    def run_codebook_review_now(
        self, endpoint=None, max_instances: Optional[int] = None
    ) -> Dict[str, Any]:
        """On-demand, synchronous re-review against the *current* codebook.

        Unlike the automatic listener (which only revisits instances a
        specific edit touched), this re-labels every instance that has a
        stored LLM prediction and flags the ones whose label moved. This
        is the admin "re-review now" action — it works for any project
        with a configured labeling endpoint, independent of whether the
        background labeling thread is running.

        Returns a summary: {relabeled, flagged, skipped, reason?}.
        """
        task_dir, project = self._codebook_ids()
        return self._sweep_codebook_review(
            task_dir, project, affected=None, endpoint=endpoint,
            max_instances=max_instances)

    def _sweep_codebook_review(
        self, task_dir: str, project: str, *,
        affected: Optional[Dict[str, str]] = None, endpoint=None,
        max_instances: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Core re-label/compare sweep shared by the automatic listener
        and the on-demand action.

        ``affected`` (name -> change_id) restricts the sweep to the
        instances whose stored label used one of those codes and stamps
        each flag with the originating change. ``affected=None`` sweeps
        every stored prediction (the full manual re-review). Returns a
        summary dict; never raises.
        """
        summary: Dict[str, Any] = {
            "relabeled": 0, "flagged": 0, "skipped": 0, "deduped": 0}
        try:
            from potato.codebook import review
        except Exception:
            summary["reason"] = "review module unavailable"
            return summary
        if endpoint is None:
            try:
                endpoint = self.llm_labeling_thread._get_endpoint()
            except Exception:
                endpoint = None
        if endpoint is None:
            logger.info("Codebook review: no labeling endpoint; skipping")
            summary["reason"] = "no labeling endpoint configured"
            return summary

        def touches(label: Any) -> bool:
            if affected is None:
                return True  # full sweep
            if isinstance(label, (list, tuple, set)):
                return any(str(x) in affected for x in label)
            return str(label) in affected

        def change_for(label: Any) -> Optional[str]:
            if affected is None:
                return None
            if isinstance(label, (list, tuple, set)):
                for x in label:
                    if str(x) in affected:
                        return affected[str(x)]
                return None
            return affected.get(str(label))

        for iid, schemas in self.get_all_llm_predictions().items():
            for schema_name, pred in schemas.items():
                if not touches(pred.predicted_label):
                    continue
                change_id = change_for(pred.predicted_label)
                # De-dup: an instance must not accumulate multiple OPEN
                # flags for the same originating change. If one is already
                # open for this (instance, schema, change_id), skip the
                # re-label entirely (also saves a wasted LLM call). A
                # resolved/dismissed flag no longer blocks, so a genuinely
                # new change re-flags. change_id is None for the full
                # on-demand sweep, so re-running it dedupes against itself.
                if review.has_open_flag(
                        task_dir, project, iid,
                        schema_name=schema_name, change_id=change_id):
                    summary["deduped"] += 1
                    continue
                if (max_instances is not None
                        and summary["relabeled"] >= max_instances):
                    return summary
                text = self._get_instance_text(iid)
                if not text:
                    summary["skipped"] += 1
                    continue
                try:
                    new = self.llm_labeling_thread._label_instance(
                        iid, text, schema_name, endpoint=endpoint)
                except Exception:
                    summary["skipped"] += 1
                    continue
                if new is None or new.error:
                    summary["skipped"] += 1
                    continue
                summary["relabeled"] += 1
                # evaluate_relabels applies the significance policy and
                # only persists a flag when the change is significant.
                flags = review.evaluate_relabels(
                    task_dir, project=project,
                    change_id=change_id,
                    relabels=[{
                        "instance_id": iid,
                        "schema_name": schema_name,
                        "old_label": pred.predicted_label,
                        "new_label": new.label,
                        "old_confidence": pred.confidence_score,
                        "new_confidence": new.confidence,
                    }])
                summary["flagged"] += len(flags)
        return summary

    # === Codebook-driven agreement relabel (annotation phase) ===

    def _snapshot_codebook(
        self, task_dir: str, project: str
    ) -> List[Dict[str, Any]]:
        """Full, self-contained copy of every code's rich fields, for
        codebook_version_history — independent of the live codebook, so
        looking at a past version later doesn't depend on nothing having
        since renamed/deleted a code it referenced."""
        from potato.codebook.codebook import Codebook
        from potato.codebook.store import RICH_FIELDS
        cb = Codebook.load(task_dir, project)
        snapshot = []
        for code in cb.details_in_order():
            entry = {"id": code.get("id"), "name": code.get("name")}
            for rich_field in RICH_FIELDS:
                if rich_field in code:
                    entry[rich_field] = code[rich_field]
            snapshot.append(entry)
        return snapshot

    def _run_codebook_agreement_relabel(
        self, task_dir: str, project: str, revision: int,
        label_names: Optional[Set[str]] = None,
    ) -> None:
        """Background sweep: fresh LLM prediction for already
        human-labeled instances, compared against the human label already
        on file (never re-asks the human), so agreement_metrics stays
        accurate to the current codebook without demanding manual rework
        for every edit.

        ``label_names``, when given, scopes the sweep to only the
        instances "connected" to that part of the codebook — those whose
        current LLM prediction is one of these label names — instead of
        every human-labeled instance, so an edit to one label doesn't pay
        the cost of re-checking every other label's instances too. A
        part-scoped sweep never touches codebook_version_history (whole-
        codebook snapshots the rollback/export flows depend on); it logs
        to the bounded _codebook_part_relabel_log instead.

        ``label_names=None`` (the default) is a full sweep over every
        human-labeled instance — used for the fallback bucket (an edit
        that couldn't be attributed to a specific label) and for an
        explicit whole-codebook re-verify (e.g. restore_codebook_version)
        — and is the only kind that writes a codebook_version_history
        entry. Best-effort; a failure here must never break annotation.
        """
        schemes = self.app_config.get('annotation_schemes', [])
        schema_name = schemes[0].get('name', 'default') if schemes else 'default'

        with self._lock:
            if self._codebook_relabel_running:
                # A sweep is already in flight (e.g. two rapid edits) —
                # let it finish; the next edit's trigger will pick up
                # whatever's still pending at that point rather than
                # running two sweeps in parallel.
                return
            self._codebook_relabel_running = True
            targets = list(self.human_labeled_ids)
            if label_names is not None:
                scoped = []
                for iid in targets:
                    prediction = self.get_llm_prediction(iid, schema_name)
                    if (prediction is not None
                            and str(prediction.predicted_label) in label_names):
                        scoped.append(iid)
                targets = scoped
            self.pending_codebook_relabel_ids = set(targets)
            self.codebook_relabel_wave_size = len(targets)
            if label_names is None:
                self.codebook_version_history[revision] = {
                    "snapshot": self._snapshot_codebook(task_dir, project),
                    "agreement_rate": None,
                    "sample_size": 0,
                    "compared": 0,
                    "agreements": 0,
                    "started_at": time.time(),
                    "completed_at": None,
                }
            self._save_state()

        try:
            endpoint = self.llm_labeling_thread._get_endpoint()
        except Exception:
            endpoint = None
        if endpoint is None:
            logger.info(
                "Codebook agreement relabel: no labeling endpoint; skipping")
            with self._lock:
                self._codebook_relabel_running = False
                self.pending_codebook_relabel_ids = set()
                # Nothing actually got re-verified, so the pending batch
                # is still unresolved — leave it counted and stale.
            return

        # The sweep is actually going to run now, so the batch of edits
        # that triggered it is spoken for. Any further edits that land
        # while it's in flight bump the counter(s) again and keep/re-set
        # stale once it completes (see below).
        with self._lock:
            if label_names is None:
                self._codebook_changes_since_relabel = 0
                self._codebook_part_pending_changes.clear()
            else:
                for name in label_names:
                    self._codebook_part_pending_changes.pop(name, None)
            self._recompute_agreement_staleness()

        compared = 0
        agreements = 0

        for instance_id in targets:
            try:
                with self._lock:
                    prediction = self.get_llm_prediction(instance_id, schema_name)
                    human_label = prediction.human_label if prediction else None
                if human_label is None:
                    continue
                text = self._get_instance_text(instance_id)
                if not text:
                    continue
                new = self.llm_labeling_thread._label_instance(
                    instance_id, text, schema_name, endpoint=endpoint)
                if new is None or new.error:
                    continue
                with self._lock:
                    self._apply_codebook_relabel(
                        instance_id, schema_name, new, human_label)
                    compared += 1
                    if self._check_agreement(new.label, human_label, schema_name):
                        agreements += 1
            except Exception:
                logger.debug(
                    "codebook agreement relabel failed for %s", instance_id,
                    exc_info=True)
            finally:
                with self._lock:
                    self.pending_codebook_relabel_ids.discard(instance_id)

        with self._lock:
            if label_names is None:
                entry = self.codebook_version_history.get(revision)
                if entry is not None:
                    entry["sample_size"] = compared
                    entry["compared"] = compared
                    entry["agreements"] = agreements
                    entry["agreement_rate"] = (
                        (agreements / compared) if compared else None)
                    entry["completed_at"] = time.time()
            else:
                self._codebook_part_relabel_log.append({
                    "revision": revision,
                    "label_names": sorted(label_names),
                    "compared": compared,
                    "agreements": agreements,
                    "agreement_rate": (
                        (agreements / compared) if compared else None),
                    "completed_at": time.time(),
                })
                self._codebook_part_relabel_log = (
                    self._codebook_part_relabel_log[-50:])
            self._codebook_relabel_running = False
            # Only clear stale (overall, or for this part) if nothing new
            # landed while this sweep was running — otherwise those edits
            # still need their own sweep and should keep reading as stale.
            self._recompute_agreement_staleness()
            self._save_state()
        logger.info(
            "[Codebook Relabel] revision %d%s: %d/%d agree (%s)",
            revision,
            f" [{', '.join(sorted(label_names))}]" if label_names else "",
            agreements, compared,
            f"{agreements/compared:.1%}" if compared else "n/a")

    def _apply_codebook_relabel(
        self, instance_id: str, schema_name: str, new_result, human_label: Any,
    ) -> None:
        """Overwrite the LLM side of one prediction with a fresh result and
        recompute agreement against the human label already on file —
        the codebook-relabel analog of record_human_label()'s
        already-compared replace-not-add bookkeeping, but never touching
        the human's own answer. Caller holds self._lock."""
        prediction = self.get_llm_prediction(instance_id, schema_name)
        if prediction is None:
            return
        already_compared = prediction.human_label is not None
        previous_agreement = prediction.agrees_with_human

        prediction.predicted_label = new_result.label
        prediction.confidence_score = new_result.confidence
        prediction.reasoning = getattr(
            new_result, 'reasoning', prediction.reasoning)
        agrees = self._check_agreement(new_result.label, human_label, schema_name)
        prediction.agrees_with_human = agrees

        if already_compared:
            if previous_agreement:
                self.agreement_metrics.agreements -= 1
            else:
                self.agreement_metrics.disagreements -= 1
        else:
            self.agreement_metrics.total_compared += 1

        if agrees:
            self.agreement_metrics.agreements += 1
            self.disagreement_ids.discard(instance_id)
        else:
            self.agreement_metrics.disagreements += 1
            self.disagreement_ids.add(instance_id)
        self.agreement_metrics.update_rate()
        # A codebook-driven relabel supersedes whatever disagreement
        # state existed before it — if this now disagrees, it's a fresh
        # disagreement under the current codebook, not a leftover one a
        # human already explained under an older version.
        prediction.disagreement_resolved = False

    def get_codebook_relabel_progress(self) -> Dict[str, Any]:
        """Progress of the current codebook-driven relabel sweep, for the
        sidebar progress bar. total=0 when nothing is running/pending."""
        with self._lock:
            pending = len(self.pending_codebook_relabel_ids)
            total = self.codebook_relabel_wave_size
            done = max(total - pending, 0)
            return {
                'running': self._codebook_relabel_running,
                'pending': pending,
                'total': total,
                'done': done,
                'percent_complete': (
                    round((done / total * 100), 1) if total else 100.0),
            }

    # === Component Properties ===

    @property
    def edge_case_synthesizer(self):
        """Lazy-initialized edge case synthesizer."""
        if self._edge_case_synthesizer is None:
            from .edge_case_synthesizer import EdgeCaseSynthesizer
            self._edge_case_synthesizer = EdgeCaseSynthesizer(
                self.app_config, self.config
            )
        return self._edge_case_synthesizer

    @property
    def edge_case_rule_manager(self):
        """Lazy-initialized edge case rule manager."""
        if self._edge_case_rule_manager is None:
            from .edge_case_rules import EdgeCaseRuleManager
            self._edge_case_rule_manager = EdgeCaseRuleManager(
                state_dir=self.config.state_dir
            )
            self._edge_case_rule_manager.load_state()
        return self._edge_case_rule_manager

    @property
    def contrast_set_generator(self):
        """Lazy-initialized contrast set generator."""
        if self._contrast_set_generator is None:
            from .contrast_sets import ContrastSetGenerator
            self._contrast_set_generator = ContrastSetGenerator(
                self.app_config, self.config
            )
        return self._contrast_set_generator

    @property
    def prompt_manager(self):
        """Lazy-initialized prompt manager."""
        if self._prompt_manager is None:
            from .prompt_manager import PromptManager
            self._prompt_manager = PromptManager(self.app_config, self.config)
        return self._prompt_manager

    @property
    def instance_selector(self):
        """Lazy-initialized instance selector."""
        if self._instance_selector is None:
            from .instance_selector import InstanceSelector, SelectionWeights
            weights = SelectionWeights(
                low_confidence=self.config.instance_selection.low_confidence_weight,
                diverse=self.config.instance_selection.diversity_weight,
                random=self.config.instance_selection.random_weight,
                disagreement=self.config.instance_selection.disagreement_weight,
                edge_case_rule=self.config.instance_selection.edge_case_rule_weight,
                cartography=self.config.instance_selection.cartography_weight,
                llm_predicted=self.config.instance_selection.llm_predicted_weight,
            )
            self._instance_selector = InstanceSelector(weights, self.app_config)
            self._instance_selector.configure_curriculum(
                self.config.instance_selection.curriculum)
        return self._instance_selector

    @property
    def validation_tracker(self):
        """Lazy-initialized validation tracker."""
        if self._validation_tracker is None:
            from .validation_tracker import ValidationTracker
            self._validation_tracker = ValidationTracker(self.app_config)
        return self._validation_tracker

    @property
    def llm_labeling_thread(self):
        """Lazy-initialized LLM labeling thread."""
        if self._llm_labeling_thread is None:
            from .llm_labeler import LLMLabelingThread
            self._llm_labeling_thread = LLMLabelingThread(
                config=self.app_config,
                solo_config=self.config,
                prompt_getter=self.get_current_prompt_text,
                result_callback=self._handle_labeling_result,
                prompt_version_getter=lambda: self.current_prompt_version,
                examples_getter=self.get_icl_examples,
            )
            if self.config.cache.enabled:
                from .label_cache import LabelCache
                self._llm_labeling_thread.label_cache = LabelCache(self.config.state_dir)
        return self._llm_labeling_thread

    @property
    def prompt_optimizer(self):
        """Lazy-initialized prompt optimizer."""
        if not hasattr(self, '_prompt_optimizer') or self._prompt_optimizer is None:
            from .prompt_optimizer import PromptOptimizer
            self._prompt_optimizer = PromptOptimizer(
                config=self.app_config,
                solo_config=self.config,
                prompt_getter=self.get_current_prompt_text,
                prompt_setter=self.update_prompt,
                examples_getter=self._get_labeled_examples_for_optimization,
            )
        return self._prompt_optimizer

    @property
    def confidence_router(self):
        """Lazy-initialized confidence router for cascaded escalation."""
        if self._confidence_router is None and self.config.confidence_routing.enabled:
            from .confidence_router import ConfidenceRouter
            from .llm_labeler import LLMLabelingThread
            self._confidence_router = ConfidenceRouter(
                routing_config=self.config.confidence_routing,
                label_fn=self.llm_labeling_thread._label_instance,
                endpoint_factory=LLMLabelingThread.create_endpoint_from_model_config,
            )
        return self._confidence_router

    def get_icl_examples(
        self, max_per_label: int = 1, max_total: int = 5, *,
        instance_text: Optional[str] = None, query_vec=None, endpoint=None,
    ) -> List[Dict[str, str]]:
        """Get in-context learning examples for the labeling prompt.

        Measured toggle (Phase E, ``config.icl.selection_strategy``):
          - "static_gain" (default): the existing behavior — validated-library
            gain ranking, then human-LLM agreement fallback. Unchanged.
          - "per_instance_retrieval": rank validated examples by blended
            similarity-to-instance + proven val_accuracy_gain, MMR-diversified
            with a per-label coverage floor. Falls back to the static path
            when there is no embedder OR the validated corpus is too sparse
            to retrieve meaningfully (Req 3).

        Args:
            max_per_label: Maximum examples per label (static path / floor).
            max_total: Maximum total examples.
            instance_text: The text being labeled (enables per-instance mode).
            query_vec / endpoint: a shared instance embedding + endpoint so we
                don't re-embed the query (Req 5).

        Returns:
            List of {"text": "...", "label": "..."} dicts.
        """
        icl_cfg = getattr(self.config, 'icl', None)
        if (instance_text and icl_cfg is not None
                and icl_cfg.selection_strategy == 'per_instance_retrieval'):
            retrieved = self._retrieve_icl_examples(
                instance_text, max_total=max_total,
                query_vec=query_vec, endpoint=endpoint)
            if retrieved is not None:
                return retrieved
            # else: sparse corpus / no embedder -> fall through to static.

        return self._static_icl_examples(max_per_label, max_total)

    def _retrieve_icl_examples(
        self, instance_text: str, *, max_total: int,
        query_vec=None, endpoint=None,
    ) -> Optional[List[Dict[str, str]]]:
        """Per-instance retrieval path. Returns None to signal the caller to
        fall back (no embedder, or the validated corpus is below
        ``icl.min_corpus`` — Req 3)."""
        icl_cfg = self.config.icl
        lib = getattr(self, '_icl_library', None)
        entries_src = lib.list_all() if lib is not None else []
        if len(entries_src) < icl_cfg.min_corpus:
            return None  # sparse corpus -> blend/fallback to agreement path
        try:
            from potato.rag import indexer, retriever
            from potato.rag.embedding_endpoint import EmbeddingError
            task_dir, project = self._codebook_ids()
            entries = [{
                "instance_id": e.instance_id, "text": e.text,
                "label": e.label, "gain": e.val_accuracy_gain,
            } for e in entries_src]
            try:
                ep = endpoint or indexer._endpoint_for(
                    task_dir, project, self.config.embedding, None)
                indexer.sync_icl_entries(
                    task_dir, project, entries,
                    endpoint=ep, config=self.config.embedding)
                results = retriever.retrieve_icl_examples(
                    task_dir, project, instance_text, k=max_total,
                    query_vec=query_vec, endpoint=ep,
                    config=self.config.embedding,
                    min_per_label=icl_cfg.min_per_label,
                    gain_weight=icl_cfg.gain_weight,
                    mmr_lambda=icl_cfg.mmr_lambda)
            except EmbeddingError:
                return None  # no embedder -> fall back to static path
            if not results:
                return None
            return [{'text': r['text'], 'label': r['label']} for r in results]
        except Exception:
            logger.debug("[ICL] per-instance retrieval failed; "
                         "falling back to static", exc_info=True)
            return None

    def _static_icl_examples(
        self, max_per_label: int = 1, max_total: int = 5,
    ) -> List[Dict[str, str]]:
        """Static selection (the pre-Phase-E behavior): validated-library
        gain ranking first, then human-LLM agreement fallback."""
        examples: List[Dict[str, str]] = []

        # Pull from validated ICL library first (strongest signal)
        if hasattr(self, '_icl_library') and self._icl_library is not None:
            try:
                validated = self._icl_library.get_examples(
                    max_per_label=max_per_label,
                    max_total=max_total,
                )
                for ex in validated:
                    # Strip principle field; labeling prompt wants just text+label
                    examples.append({
                        'text': ex.get('text', ''),
                        'label': ex.get('label', ''),
                    })
            except Exception as e:
                logger.debug(f"[ICL] Failed to read validated library: {e}")

        # If we still have room, fall back to auto-selected agreements
        if len(examples) < max_total:
            with self._lock:
                used_labels = {e['label'] for e in examples}
                by_label: Dict[str, List[Dict[str, str]]] = {}
                for instance_id in self.human_labeled_ids:
                    if instance_id not in self.predictions:
                        continue
                    for schema_name, pred in self.predictions[instance_id].items():
                        if not pred.agrees_with_human or pred.human_label is None:
                            continue
                        label = str(pred.human_label)
                        if label not in by_label:
                            by_label[label] = []
                        # Don't duplicate labels already covered by validated entries
                        slots_used = used_labels.count(label) if isinstance(used_labels, list) else (1 if label in used_labels else 0)
                        if len(by_label[label]) + slots_used < max_per_label:
                            text = self._get_instance_text(instance_id)
                            if text:
                                by_label[label].append({
                                    'text': text[:200],
                                    'label': label,
                                })

                for label_examples in by_label.values():
                    for ex in label_examples:
                        if len(examples) >= max_total:
                            break
                        examples.append(ex)

        return examples[:max_total]

    def _get_labeled_examples_for_optimization(self) -> List[Dict[str, Any]]:
        """Get labeled examples for prompt optimization."""
        examples = []
        with self._lock:
            for instance_id in self.human_labeled_ids:
                if instance_id in self.predictions:
                    for schema_name, pred in self.predictions[instance_id].items():
                        examples.append({
                            'instance_id': instance_id,
                            'text': self._get_instance_text(instance_id),
                            'predicted_label': pred.predicted_label,
                            'human_label': pred.human_label,
                            'actual_label': pred.human_label,
                            'agrees': pred.agrees_with_human,
                        })
        return examples

    @property
    def guideline_updater(self):
        """Lazy-initialized guideline updater."""
        if not hasattr(self, '_guideline_updater') or self._guideline_updater is None:
            from .guideline_updater import GuidelineUpdater
            self._guideline_updater = GuidelineUpdater(
                self.app_config, self.config
            )
        return self._guideline_updater

    def get_prompt_feedback(
        self, instance_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """LLM-generated targeted feedback on the current prompt (the
        "Get Feedback" button) — purely advisory, applies nothing.
        ``instance_id``, if given, renders the exact per-instance prompt
        (via get_prompt_preview); otherwise falls back to the base
        prompt text alone. Returns {"feedback": [...]} — never raises."""
        from .prompt_feedback import get_prompt_feedback as _get_feedback

        full_prompt = None
        if instance_id:
            preview = self.get_prompt_preview(instance_id)
            full_prompt = preview and preview.get('full_prompt')
        if not full_prompt:
            full_prompt = self.get_current_prompt_text()
        if not full_prompt:
            return {"feedback": [],
                     "reason": "No prompt available to review"}

        endpoint = self.llm_labeling_thread._get_summary_endpoint()
        if endpoint is None:
            return {"feedback": [],
                     "reason": "no revision/labeling model configured"}

        examples = self.get_instances_for_review()
        feedback = _get_feedback(full_prompt, endpoint, examples=examples)
        return {"feedback": feedback}

    def suggest_codebook_edits_from_notes(
        self, since: float = 0.0
    ) -> Dict[str, Any]:
        """Analyze accumulated validation/disagreement notes
        (annotation_notes.py) and stage any resulting codebook-edit
        proposals via the existing propose/human-confirm flow. Returns
        {"proposals": [...], "reason"?: str} — never raises."""
        from .notes_feedback import suggest_from_notes
        task_dir, project = self._codebook_ids()
        endpoint = self.llm_labeling_thread._get_summary_endpoint()
        if endpoint is None:
            return {"proposals": [],
                     "reason": "no revision/labeling model configured"}
        proposals = suggest_from_notes(
            task_dir, project, endpoint=endpoint, since=since)
        return {"proposals": proposals}

    def record_edge_case_label(
        self, case_id: str, label: str, notes: Optional[str] = None
    ) -> bool:
        """Record a human label for a synthesized edge case and persist
        immediately. Without the explicit save here, labels only reach
        disk whenever some unrelated later action happens to trigger one
        — so a restart shortly after labeling (exactly the case
        edge_case_synthesis_data/contrast_set_data persistence exists
        for) would still lose them in practice."""
        result = self.edge_case_synthesizer.record_label(case_id, label, notes)
        if result:
            self._save_state()
        return result

    def generate_contrast_pairs(self) -> List[Any]:
        """Prepare one empty, label-flipping contrast pair per labeled
        edge case for the human to write (see contrast_sets.py). Returns
        the prepared pairs; a case whose synthesized boundary has fewer
        than two distinct labels is skipped since there's no target to
        aim the edit at."""
        labeled_cases = self.edge_case_synthesizer.get_labeled_edge_cases()
        pairs = self.contrast_set_generator.prepare_pairs_for_writing(
            labeled_cases)
        self._save_state()
        return pairs

    def record_contrast_edit(
        self, pair_id: str, edited_text: str, notes: Optional[str] = None,
    ) -> bool:
        """Record the human's own minimal edit for a contrast pair and
        persist immediately, for the same reason as
        record_edge_case_label."""
        result = self.contrast_set_generator.record_human_edit(
            pair_id, edited_text, notes=notes)
        if result:
            self._save_state()
        return result

    def skip_contrast_pairs(self, pair_id: Optional[str] = None) -> int:
        """Skip one unwritten contrast pair, or all of them (pair_id=None),
        and persist. Skipped pairs teach nothing and propose no rules."""
        n = self.contrast_set_generator.skip_pair(pair_id)
        if n:
            self._save_state()
        return n

    def propose_rules_from_contrast_pairs(self) -> Dict[str, Any]:
        """Group written contrast pairs by the label pair they contrast,
        ask the LLM to propose a distinguishing codebook rule for each, and
        stage the result via the existing propose/human-confirm flow.
        Returns {"proposals_created": N} — never raises."""
        from .contrast_sets import propose_rules_from_contrast_pairs as _propose

        reviewed = self.contrast_set_generator.get_reviewed_pairs()
        if not reviewed:
            return {"proposals_created": 0}

        # A double-click or resubmitted edit POST for the last unwritten
        # pair would otherwise reach here twice and stage the same
        # proposals twice — only the first caller proceeds.
        if not self.contrast_set_generator.try_claim_rule_proposal():
            return {"proposals_created": 0}

        endpoint = self.llm_labeling_thread._get_summary_endpoint()
        if endpoint is None:
            return {"proposals_created": 0,
                     "reason": "no revision/labeling model configured"}

        task_dir, project = self._codebook_ids()
        proposals = _propose(
            task_dir, project, reviewed, endpoint=endpoint,
            actor="contrast_set_llm")
        self._save_state()
        return {"proposals_created": len(proposals)}

    def _maybe_auto_suggest_from_notes(self) -> None:
        """Best-effort: after a rationale note is saved (disagreement
        resolution or validation), check whether it's worth asking the LLM
        for codebook-edit suggestions from accumulated notes.

        Without this, notes just sit in storage until someone remembers to
        click "Suggest edits from notes" in the tray — so human
        explanations never actually reach the codebook/prompt on their
        own. Still proposal-only (nothing is applied without a human
        clicking Confirm in the tray, same as every other model-authored
        codebook edit); this just makes sure proposals actually get
        generated. Throttled so a burst of notes doesn't fire an LLM call
        per note, and never raises — this piggybacks on the
        disagreement/validation flow and must not break it.
        """
        now = time.time()
        with self._lock:
            if now - self._last_notes_suggest_run < self._NOTES_SUGGEST_MIN_INTERVAL:
                return
            self._last_notes_suggest_run = now
            cursor = self._notes_suggest_since
            self._notes_suggest_since = now

        def _run():
            try:
                self.suggest_codebook_edits_from_notes(since=cursor)
            except Exception:
                logger.debug("automatic notes-suggest pass failed",
                             exc_info=True)

        threading.Thread(
            target=_run, name="NotesSuggestThread", daemon=True
        ).start()

    @property
    def confusion_analyzer(self):
        """Lazy-initialized confusion analyzer."""
        if not hasattr(self, '_confusion_analyzer') or self._confusion_analyzer is None:
            from .confusion_analyzer import ConfusionAnalyzer
            self._confusion_analyzer = ConfusionAnalyzer(
                self.app_config, self.config
            )
        return self._confusion_analyzer

    @property
    def refinement_loop(self):
        """Lazy-initialized refinement loop."""
        if not hasattr(self, '_refinement_loop') or self._refinement_loop is None:
            from .refinement_loop import RefinementLoop
            self._refinement_loop = RefinementLoop(
                self.config, self.app_config
            )
        return self._refinement_loop

    @property
    def labeling_function_manager(self):
        """Lazy-initialized labeling function manager."""
        if (not hasattr(self, '_labeling_function_manager')
                or self._labeling_function_manager is None):
            from .labeling_functions import LabelingFunctionManager
            self._labeling_function_manager = LabelingFunctionManager(
                self.app_config, self.config
            )
        return self._labeling_function_manager

    @property
    def disagreement_explorer(self):
        """Lazy-initialized disagreement explorer."""
        if (not hasattr(self, '_disagreement_explorer')
                or self._disagreement_explorer is None):
            from .disagreement_explorer import DisagreementExplorer
            self._disagreement_explorer = DisagreementExplorer(
                self.app_config, self.config
            )
        return self._disagreement_explorer

    def get_confusion_analysis_full(self) -> Dict[str, Any]:
        """Get full confusion analysis for the dashboard.

        Returns:
            Dict with enabled, matrix_data, patterns, totals.
        """
        ca_config = self.config.confusion_analysis
        if not ca_config.enabled:
            return {'enabled': False}

        tracker = self.validation_tracker
        metrics = tracker.get_metrics()
        confusion_matrix = metrics.confusion_matrix
        comparison_history = tracker.get_comparison_history()
        label_accuracy = tracker.get_label_accuracy()

        # Get all labels from config
        labels = self.get_available_labels()

        # Enriched patterns
        analyzer = self.confusion_analyzer
        patterns = analyzer.analyze(
            comparison_history=comparison_history,
            predictions=self.predictions,
            text_getter=self._get_instance_text,
        )

        # Heatmap data
        matrix_data = analyzer.get_confusion_matrix_data(
            confusion_matrix, labels, label_accuracy
        )

        total_disagreements = sum(
            1 for r in comparison_history if not r.get('agrees')
        )

        return {
            'enabled': True,
            'matrix_data': matrix_data,
            'patterns': [p.to_dict() for p in patterns],
            'total_disagreements': total_disagreements,
            'total_compared': metrics.total_compared,
        }

    def get_disagreement_explorer_data(
        self, label_filter: Optional[str] = None
    ) -> Dict[str, Any]:
        """Get disagreement explorer data for the dashboard.

        Args:
            label_filter: Optional label to filter results by.

        Returns:
            Dict with scatter_points, disagreements, label_breakdown, summary.
        """
        tracker = self.validation_tracker
        comparison_history = tracker.get_comparison_history()

        explorer = self.disagreement_explorer
        return explorer.get_explorer_data(
            predictions=self.predictions,
            comparison_history=comparison_history,
            text_getter=self._get_instance_text,
            label_filter=label_filter,
        )

    def get_disagreement_timeline(
        self, bucket_size: int = 10
    ) -> Dict[str, Any]:
        """Get temporal disagreement trend data.

        Args:
            bucket_size: Number of comparisons per time bucket.

        Returns:
            Dict with buckets, trend, total, bucket_size.
        """
        tracker = self.validation_tracker
        comparison_history = tracker.get_comparison_history()

        explorer = self.disagreement_explorer
        return explorer.get_timeline(
            comparison_history=comparison_history,
            bucket_size=bucket_size,
        )

    def _handle_labeling_result(self, result) -> None:
        """Handle a labeling result from the LLM labeling thread."""
        if result.error:
            logger.warning(f"LLM labeling error for {result.instance_id}: {result.error}")
            return

        prediction = LLMPrediction(
            instance_id=result.instance_id,
            schema_name=result.schema_name,
            predicted_label=result.label,
            confidence_score=result.confidence,
            uncertainty_score=result.uncertainty,
            prompt_version=result.prompt_version,
            model_name=result.model_name,
            reasoning=result.reasoning,
        )
        self.set_llm_prediction(result.instance_id, result.schema_name, prediction)
        # Advance the periodic-review counter so a review becomes due after
        # `periodic_review_interval` fresh LLM labels.
        self.validation_tracker.record_llm_label(result.instance_id)
        llm_count = len(self.llm_labeled_ids)
        if llm_count % 10 == 0:
            logger.info(
                f"[LLM Progress] {llm_count} instances labeled "
                f"(latest: {result.instance_id} -> {result.label}, "
                f"conf={result.confidence:.2f})"
            )

        # Record edge case rule if present
        if (
            result.is_edge_case
            and result.edge_case_rule
            and self.config.edge_case_rules.enabled
        ):
            self.edge_case_rule_manager.record_rule_from_labeling(
                instance_id=result.instance_id,
                rule_text=result.edge_case_rule,
                condition=result.edge_case_condition or result.edge_case_rule,
                action=result.edge_case_action or "",
                confidence=result.confidence,
                label=result.label,
                prompt_version=result.prompt_version,
                model_name=result.model_name,
            )

            # Check if we should trigger clustering
            self._maybe_trigger_rule_clustering()

        # Check if we should extract labeling functions
        self._maybe_extract_labeling_functions()

        # Retroactive comparison: if a human already labeled this instance,
        # compare the LLM prediction against the stored human label.
        # This handles the case where the human annotated before the LLM.
        self._retroactive_compare(result.instance_id, result.schema_name)

    def _maybe_trigger_rule_clustering(self) -> None:
        """Check if enough unclustered rules have accumulated to trigger clustering."""
        ecr_config = self.config.edge_case_rules
        unclustered = self.edge_case_rule_manager.get_unclustered_rules()
        if len(unclustered) >= ecr_config.min_rules_for_clustering:
            self._trigger_rule_clustering()

    def _trigger_rule_clustering(self) -> None:
        """Run the rule clustering pipeline in a background thread."""
        def _run():
            try:
                from .rule_clusterer import RuleClusterer
                clusterer = RuleClusterer(
                    self.app_config,
                    self.config,
                )
                rules = self.edge_case_rule_manager.get_unclustered_rules()
                if not rules:
                    return

                categories = clusterer.run_full_pipeline(rules)

                # Assign cluster IDs to rules and store categories
                for category in categories:
                    self.edge_case_rule_manager.add_category(category)
                    for rule_id in category.member_rule_ids:
                        self.edge_case_rule_manager.set_rule_cluster(
                            rule_id, hash(category.id) % 10000
                        )
                self.edge_case_rule_manager._save_state()

                logger.info(
                    f"Rule clustering complete: {len(categories)} categories "
                    f"from {len(rules)} rules"
                )
            except Exception as e:
                logger.error(f"Error in rule clustering pipeline: {e}")

        thread = threading.Thread(
            target=_run,
            name="RuleClusteringThread",
            daemon=True,
        )
        thread.start()

    def apply_approved_rules(self) -> Dict[str, Any]:
        """Apply approved edge case rules by injecting them into the prompt.

        Returns:
            Dict with success status, new prompt version, and re-annotation info
        """
        ecr = self.edge_case_rule_manager
        approved = ecr.get_approved_categories()

        # Filter to only unincorporated categories
        unincorporated = [
            c for c in approved
            if c.incorporated_into_prompt_version is None
        ]

        if not unincorporated:
            return {
                'success': False,
                'error': 'No unincorporated approved categories',
            }

        # Inject rules into prompt
        current_prompt = self.get_current_prompt_text()
        updated_prompt = self.guideline_updater.inject_rules_into_prompt(
            current_prompt, unincorporated
        )

        # Create new prompt version
        old_version = self.current_prompt_version
        new_pv = self.create_prompt_version(
            updated_prompt,
            created_by='edge_case_rule_injection',
            source_description=(
                f"Injected {len(unincorporated)} edge case rule categories"
            ),
        )

        # Mark categories as incorporated
        for cat in unincorporated:
            ecr.mark_category_incorporated(cat.id, new_pv.version)

        # Feed the canonical guideline doc that the RAG substrate indexes.
        # This is the explicit, non-circular guideline source of truth
        # (Amendment 2): the producer writes the rules here; the RAG indexer
        # reads from here, not from the assembled prompt. Best-effort.
        try:
            from potato.rag.guidelines import append_guidelines
            task_dir, project = self._codebook_ids()
            rules_text = "\n".join(
                f"- {cat.summary_rule}" for cat in unincorporated
                if getattr(cat, "summary_rule", None))
            if rules_text:
                append_guidelines(task_dir, project, rules_text)
        except Exception:
            logger.debug("RAG guideline sync skipped", exc_info=True)

        result = {
            'success': True,
            'new_prompt_version': new_pv.version,
            'categories_incorporated': len(unincorporated),
            'reannotation_triggered': False,
        }

        # Trigger re-annotation if enabled
        if self.config.edge_case_rules.reannotation_enabled:
            reannotated = self._trigger_reannotation(old_version)
            result['reannotation_triggered'] = reannotated > 0
            result['reannotation_count'] = reannotated

        logger.info(
            f"Applied {len(unincorporated)} edge case rule categories, "
            f"new prompt version {new_pv.version}"
        )
        return result

    def _trigger_reannotation(self, old_prompt_version: int) -> int:
        """Remove low-confidence instances from llm_labeled_ids so they
        re-enter the labeling queue with the improved prompt.

        Records old predictions for before/after accuracy comparison.

        Args:
            old_prompt_version: The prompt version whose labels to reconsider

        Returns:
            Number of instances queued for re-annotation
        """
        candidates = self.guideline_updater.get_instances_for_reannotation(
            predictions=self.predictions,
            old_prompt_version=old_prompt_version,
            reannotation_counts=self._reannotation_counts,
        )

        with self._lock:
            # Track old predictions for before/after comparison
            if not hasattr(self, '_reannotation_history'):
                self._reannotation_history: List[Dict[str, Any]] = []

            for instance_id in candidates:
                # Record old prediction before re-annotation
                old_pred = None
                for schema_preds in self.predictions.get(instance_id, {}).values():
                    old_pred = {
                        'instance_id': instance_id,
                        'old_label': schema_preds.predicted_label,
                        'old_confidence': schema_preds.confidence_score,
                        'old_prompt_version': schema_preds.prompt_version,
                        'new_prompt_version': self.current_prompt_version,
                        'had_human_label': schema_preds.human_label is not None,
                        'human_label': schema_preds.human_label,
                        'old_agreed': schema_preds.agrees_with_human,
                    }
                    break
                if old_pred:
                    self._reannotation_history.append(old_pred)

                # Remove from llm_labeled_ids so it can be re-labeled
                self.llm_labeled_ids.discard(instance_id)
                # Track re-annotation count
                self._reannotation_counts[instance_id] = (
                    self._reannotation_counts.get(instance_id, 0) + 1
                )

            if candidates:
                self._save_state()

        logger.info(f"[Re-annotation] Queued {len(candidates)} instances for re-annotation")
        return len(candidates)

    def get_reannotation_report(self) -> Dict[str, Any]:
        """Get a before/after accuracy report for re-annotated instances.

        Returns:
            Dict with re-annotation statistics and per-instance comparisons.
        """
        if not hasattr(self, '_reannotation_history'):
            return {'total': 0, 'comparisons': []}

        comparisons = []
        improved = 0
        worsened = 0
        unchanged = 0

        with self._lock:
            for record in self._reannotation_history:
                iid = record['instance_id']
                new_pred = None
                for schema_preds in self.predictions.get(iid, {}).values():
                    if schema_preds.prompt_version > record['old_prompt_version']:
                        new_pred = schema_preds
                        break

                if new_pred is None:
                    continue  # Not yet re-annotated

                comp = {
                    'instance_id': iid,
                    'old_label': record['old_label'],
                    'new_label': new_pred.predicted_label,
                    'label_changed': record['old_label'] != new_pred.predicted_label,
                    'old_confidence': record['old_confidence'],
                    'new_confidence': new_pred.confidence_score,
                    'human_label': record['human_label'],
                }

                if record['human_label'] is not None:
                    old_correct = str(record['old_label']) == str(record['human_label'])
                    new_correct = str(new_pred.predicted_label) == str(record['human_label'])
                    comp['old_correct'] = old_correct
                    comp['new_correct'] = new_correct
                    if new_correct and not old_correct:
                        improved += 1
                    elif old_correct and not new_correct:
                        worsened += 1
                    else:
                        unchanged += 1

                comparisons.append(comp)

        return {
            'total_queued': len(self._reannotation_history),
            'total_completed': len(comparisons),
            'improved': improved,
            'worsened': worsened,
            'unchanged': unchanged,
            'comparisons': comparisons,
        }

    # === Refinement Loop ===

    def _maybe_trigger_refinement(self) -> None:
        """Check if the refinement loop should trigger after an annotation."""
        if not self.config.refinement_loop.enabled:
            return

        loop = self.refinement_loop
        if not loop.record_annotation():
            return

        logger.info(
            f"[Refinement] Trigger interval reached "
            f"(agreement_rate={self.agreement_metrics.agreement_rate:.3f}, "
            f"compared={self.agreement_metrics.total_compared}). "
            f"Starting refinement cycle {loop.cycle_count + 1}..."
        )

        # Run in background thread to avoid blocking annotation flow
        thread = threading.Thread(
            target=self._run_refinement_cycle,
            name="RefinementCycleThread",
            daemon=True,
        )
        thread.start()

    def _run_refinement_cycle(self) -> None:
        """Execute a refinement cycle in a background thread."""
        try:
            self.trigger_refinement_cycle()
        except Exception as e:
            logger.error(f"Background refinement cycle failed: {e}")

    # === New validated refinement framework ===

    def trigger_refinement_cycle(self) -> Dict[str, Any]:
        """Manually or automatically trigger a refinement cycle.

        Dispatches to the new validated framework if the configured strategy
        is in the refinement registry; otherwise the legacy path handles it.

        Returns:
            Dict with cycle results.
        """
        strategy_name = self.config.refinement_loop.refinement_strategy
        # Check if strategy is in the new registry
        try:
            from .refinement import get_strategy
            get_strategy(strategy_name)
            return self._run_validated_refinement_cycle(strategy_name)
        except KeyError:
            # Not in new registry — fall through to legacy path
            pass
        return self._run_legacy_refinement_cycle()

    def _run_legacy_refinement_cycle(self) -> Dict[str, Any]:
        """Legacy refinement path (focused_edit / generator_critic / append).

        Kept for backward compatibility. New strategies should use the
        validated framework via _run_validated_refinement_cycle.
        """
        loop = self.refinement_loop

        if loop.is_stopped:
            return {
                'success': False,
                'error': f'Refinement loop stopped: {loop.stop_reason}',
            }

        # Get current state
        metrics = self.get_agreement_metrics()
        prompt_version = self.current_prompt_version
        # The current prompt version's own rate: it is both the "after" of
        # the previous cycle and the "before" of this one. The cumulative rate
        # diluted a real gain with every comparison made before it (a +0.10
        # read as +0.014) and the loop stopped as plateaued.
        version_rate = self._version_rate(prompt_version)
        agreement_rate = (version_rate if version_rate is not None else
                          getattr(metrics, 'agreement_rate', 0.0))

        # Check for post-cycle metrics from previous cycle
        if version_rate is not None:
            loop.record_post_cycle_metrics(version_rate)

        # Get confusion patterns
        analysis = self.get_confusion_analysis_full()
        if not analysis.get('enabled'):
            return {'success': False, 'error': 'Confusion analysis not enabled'}

        # Build ConfusionPattern objects from the enriched data
        from .confusion_analyzer import ConfusionPattern, ConfusionExample
        patterns = []
        for p_data in analysis.get('patterns', []):
            patterns.append(ConfusionPattern(
                predicted_label=p_data['predicted_label'],
                actual_label=p_data['actual_label'],
                count=p_data['count'],
                percent=p_data['percent'],
                examples=[
                    ConfusionExample(
                        instance_id=e['instance_id'],
                        text=e.get('text', ''),
                        llm_reasoning=e.get('llm_reasoning'),
                        llm_confidence=e.get('llm_confidence'),
                    )
                    for e in p_data.get('examples', [])
                ],
            ))

        if not patterns:
            return {'success': True, 'message': 'No confusion patterns found'}

        # Define how to apply suggestions
        def apply_suggestions(suggestions: List[str]) -> Dict[str, Any]:
            import re as re_mod
            current_prompt = self.get_current_prompt_text()
            rules_section = "\n".join(f"- {s}" for s in suggestions)

            strategy = self.config.refinement_loop.refinement_strategy

            if strategy == "append":
                # Legacy: just append (can cause contradictions)
                guidelines_block = (
                    "## Refinement Guidelines\n\n"
                    "Based on observed confusion patterns:\n"
                )
                if guidelines_block in current_prompt:
                    updated = current_prompt.rstrip() + "\n" + rules_section + "\n"
                else:
                    updated = current_prompt + f"\n\n{guidelines_block}{rules_section}\n"
            else:
                # focused_edit and generator_critic: replace the entire
                # guidelines section with the new set of rules
                guidelines_section = (
                    "## Annotation Guidelines\n\n"
                    "When distinguishing between similar labels, follow these rules:\n"
                    f"{rules_section}\n"
                )
                # Replace existing guidelines section or append if first time
                if re_mod.search(
                    r'## (?:Refinement |Annotation )?Guidelines',
                    current_prompt
                ):
                    updated = re_mod.sub(
                        r'## (?:Refinement |Annotation )?Guidelines.*',
                        guidelines_section,
                        current_prompt,
                        flags=re_mod.DOTALL,
                    )
                else:
                    updated = current_prompt + "\n\n" + guidelines_section

            old_version = self.current_prompt_version
            new_pv = self.create_prompt_version(
                updated,
                created_by='refinement_loop',
                source_description=(
                    f"Refinement cycle: {len(suggestions)} guideline suggestions"
                ),
            )
            result = {
                'success': True,
                'new_prompt_version': new_pv.version,
                'categories_incorporated': len(suggestions),
                'reannotation_count': 0,
            }
            # Re-annotate low-confidence instances with the improved prompt
            # to verify the refinement actually helps
            reannotated = self._trigger_reannotation(old_version)
            result['reannotation_count'] = reannotated
            if reannotated > 0:
                logger.info(
                    f"[Refinement] Re-annotating {reannotated} low-confidence "
                    f"instances with new prompt v{new_pv.version}"
                )

            return result

        # Generate suggestions based on strategy
        analyzer = self.confusion_analyzer
        strategy = self.config.refinement_loop.refinement_strategy
        current_prompt_text = self.get_current_prompt_text()

        if strategy == "focused_edit":
            # Single LLM call produces all guidelines as a coherent set
            batch_guidelines = analyzer.generate_guidelines_rewrite(
                patterns, current_prompt_text
            )
            # Pre-populate a queue so generate_suggestion just pops items
            guideline_queue = list(batch_guidelines) if batch_guidelines else []
            logger.info(
                f"[Refinement] Focused edit generated {len(guideline_queue)} guidelines"
            )

        elif strategy == "generator_critic":
            # Two-pass: generate candidates then critic-filter
            batch_guidelines = analyzer.generate_and_critique_guidelines(
                patterns, current_prompt_text
            )
            guideline_queue = list(batch_guidelines) if batch_guidelines else []
            logger.info(
                f"[Refinement] Generator-critic produced {len(guideline_queue)} approved guidelines"
            )

        else:
            guideline_queue = None  # Will use per-pattern generation

        if guideline_queue is not None:
            # Batch strategies: feed pre-generated guidelines one at a time
            def generate_suggestion(pattern, current_prompt):
                if guideline_queue:
                    return guideline_queue.pop(0)
                return None
        else:
            # "append" or unknown: one suggestion per pattern (legacy)
            def generate_suggestion(pattern, current_prompt):
                return analyzer.suggest_guideline(pattern, current_prompt)

        # Run the cycle
        cycle = loop.run_cycle(
            agreement_rate=agreement_rate,
            prompt_version=prompt_version,
            confusion_patterns=patterns,
            apply_suggestions_fn=apply_suggestions,
            generate_suggestion_fn=generate_suggestion,
            current_prompt=current_prompt_text,
        )

        logger.info(
            f"Refinement cycle {cycle.cycle_number} completed: "
            f"status={cycle.status}, suggestions={cycle.suggestions_generated}"
        )

        return {
            'success': True,
            'cycle': cycle.to_dict(),
        }

    # === Validated refinement framework ===

    def _get_icl_library(self):
        """Lazy-initialize the persistent ICL library for this dataset."""
        if not hasattr(self, '_icl_library') or self._icl_library is None:
            from .refinement.icl_library import ICLLibrary
            self._icl_library = ICLLibrary()
        return self._icl_library

    def _run_validated_refinement_cycle(self, strategy_name: str) -> Dict[str, Any]:
        """Run a refinement cycle using the validated framework.

        Flow:
          1. Load strategy from registry
          2. Split disagreements 70/30 into train/val
          3. Strategy proposes candidates based on train
          4. Evaluator scores each candidate on val set
          5. If best > baseline by min_improvement, apply (or queue for approval)
          6. Otherwise increment failure counter; stop after N consecutive failures
        """
        from .refinement import (
            get_strategy,
            ValidationSplit,
            CandidateEvaluator,
        )
        from .refinement.base import CandidateKind, RefinementResult
        from .refinement.icl_library import ICLEntry
        from datetime import datetime

        rl_config = self.config.refinement_loop
        loop = self.refinement_loop

        if loop.is_stopped:
            return {'success': False, 'error': f'Refinement loop stopped: {loop.stop_reason}'}

        # Record post-cycle metrics from the previous cycle, on the current
        # prompt version's comparisons only (see run_refinement_cycle).
        version_rate = self._version_rate(self.current_prompt_version)
        if version_rate is not None:
            loop.record_post_cycle_metrics(version_rate)

        # Instantiate strategy
        try:
            strategy_cls = get_strategy(strategy_name)
        except KeyError as e:
            return {'success': False, 'error': str(e)}
        strategy = strategy_cls(manager=self, solo_config=self.config)

        # Get comparison history
        comparisons = self.validation_tracker.get_comparison_history()
        if not comparisons:
            return {'success': False, 'error': 'No comparison history yet'}

        # Split into train/val
        splitter = ValidationSplit(
            val_ratio=rl_config.validation_split_ratio,
            min_val=rl_config.min_val_size,
            prefer_consistent=rl_config.prefer_consistent_disagreements,
        )
        split_result = splitter.split(
            comparisons, prompt_version=self.current_prompt_version
        )

        if not split_result.val:
            logger.info(
                f"[Refinement-Validated] Not enough disagreements for val split "
                f"(need {rl_config.min_val_size}); skipping cycle"
            )
            return {
                'success': True,
                'message': 'Not enough disagreements for validation split',
                'strategy': strategy_name,
            }

        # Build confusion patterns from training data
        patterns = self._build_patterns_from_comparisons(split_result.train)

        # Let strategy propose candidates
        current_prompt = self.get_current_prompt_text()
        try:
            candidates = strategy.propose_candidates(
                patterns=patterns,
                current_prompt=current_prompt,
                train_comparisons=split_result.train,
            )
        except Exception as e:
            logger.error(f"[Refinement-Validated] Strategy {strategy_name} propose_candidates failed: {e}")
            return {'success': False, 'error': str(e)}

        logger.info(
            f"[Refinement-Validated] Strategy '{strategy_name}' proposed "
            f"{len(candidates)} candidate(s); val size={len(split_result.val)}"
        )

        if not candidates:
            self._handle_refinement_failure(strategy_name, reason='no_candidates')
            return {
                'success': True,
                'strategy': strategy_name,
                'message': 'No candidates proposed',
                'failure_count': self._refinement_consecutive_failures,
            }

        # Build evaluator
        evaluator = CandidateEvaluator(
            label_fn=self._label_with_candidate,
            get_text_fn=self._get_instance_text,
        )

        # Baseline: current prompt accuracy on val set
        baseline_eval = evaluator.evaluate(
            candidate_prompt=current_prompt,
            val_comparisons=split_result.val,
            sample_size=rl_config.eval_sample_size,
        )
        baseline_acc = baseline_eval.accuracy
        val_sample_ids = [p['instance_id'] for p in baseline_eval.per_instance]

        logger.info(
            f"[Refinement-Validated] Baseline val accuracy: {baseline_acc:.3f} "
            f"({baseline_eval.correct_count}/{baseline_eval.total})"
        )

        # Evaluate each candidate on the SAME val sample as baseline
        candidate_accs = {}
        best_idx = None
        best_acc = baseline_acc + rl_config.min_val_improvement

        for i, cand in enumerate(candidates):
            try:
                eval_prompt = self._build_eval_prompt_for_candidate(
                    cand, current_prompt
                )
            except Exception as e:
                logger.warning(f"[Refinement-Validated] candidate {i} prompt build failed: {e}")
                continue

            # Evaluate on the same val sample as baseline
            result = evaluator.evaluate(
                candidate_prompt=eval_prompt,
                val_comparisons=[c for c in split_result.val if c['instance_id'] in val_sample_ids],
            )
            candidate_accs[i] = result.accuracy
            logger.info(
                f"[Refinement-Validated] Candidate {i} ({cand.kind.value}, "
                f"{cand.proposed_by}): {result.accuracy:.3f} "
                f"({result.correct_count}/{result.total})"
            )
            if result.accuracy > best_acc:
                best_acc = result.accuracy
                best_idx = i

        # Build result object
        ref_result = RefinementResult(
            success=False,
            strategy=strategy_name,
            all_candidates=candidates,
            val_baseline_accuracy=baseline_acc,
            val_candidate_accuracies=candidate_accs,
            val_sample_ids=val_sample_ids,
            train_sample_size=len(split_result.train),
            val_sample_size=len(val_sample_ids),
            dry_run=rl_config.dry_run,
        )

        # If no candidate beats baseline → failure
        if best_idx is None:
            ref_result.failure_reason = 'no_candidate_beat_baseline'
            self._handle_refinement_failure(strategy_name, reason='validation_failed')
            self._log_refinement_cycle(ref_result)
            return ref_result.to_dict() | {
                'message': f'No candidate beat baseline ({baseline_acc:.3f})',
                'failure_count': self._refinement_consecutive_failures,
            }

        winner = candidates[best_idx]
        ref_result.applied_candidate = winner
        ref_result.success = True

        # Dry run: log but don't apply
        if rl_config.dry_run:
            logger.info(
                f"[Refinement-Validated] DRY RUN: would apply candidate {best_idx} "
                f"({winner.kind.value}, +{best_acc - baseline_acc:.3f} accuracy)"
            )
            ref_result.failure_reason = None
            self._log_refinement_cycle(ref_result)
            return ref_result.to_dict()

        # Queue for approval OR apply immediately
        if rl_config.require_approval:
            self._queue_refinement_for_approval(ref_result)
            logger.info(
                f"[Refinement-Validated] Candidate queued for admin approval "
                f"(+{best_acc - baseline_acc:.3f} improvement)"
            )
            return ref_result.to_dict() | {'status': 'queued_for_approval'}

        # Apply the winning candidate
        self._apply_refinement_candidate(winner, best_acc - baseline_acc)
        self._refinement_consecutive_failures = 0  # success resets counter
        self._log_refinement_cycle(ref_result)
        logger.info(
            f"[Refinement-Validated] APPLIED candidate {best_idx} "
            f"({winner.kind.value}, +{best_acc - baseline_acc:.3f} "
            f"over baseline {baseline_acc:.3f})"
        )
        self._save_state()

        return ref_result.to_dict()

    def _build_patterns_from_comparisons(self, comparisons: List[Dict[str, Any]]):
        """Build ConfusionPattern list from a subset of comparison history."""
        from .confusion_analyzer import ConfusionPattern, ConfusionExample
        from collections import defaultdict

        groups = defaultdict(list)
        for c in comparisons:
            if c.get('agrees'):
                continue
            key = (str(c['llm_label']), str(c['human_label']))
            groups[key].append(c)

        ca_config = self.config.confusion_analysis
        patterns = []
        total_disagreements = sum(1 for c in comparisons if not c.get('agrees'))

        for (predicted, actual), records in groups.items():
            if len(records) < ca_config.min_instances_for_pattern:
                continue

            percent = (len(records) / total_disagreements * 100) if total_disagreements > 0 else 0.0

            examples = []
            for record in records[:5]:
                iid = record['instance_id']
                text = self._get_instance_text(iid) or ''
                examples.append(ConfusionExample(
                    instance_id=iid,
                    text=text[:200],
                    llm_reasoning=None,
                    llm_confidence=None,
                ))

            patterns.append(ConfusionPattern(
                predicted_label=predicted,
                actual_label=actual,
                count=len(records),
                percent=round(percent, 1),
                examples=examples,
            ))

        patterns.sort(key=lambda p: p.count, reverse=True)
        return patterns[:ca_config.max_patterns]

    def _get_eval_endpoint(self) -> Optional[Any]:
        """Get (or lazily create) the dedicated low-temperature endpoint used
        for candidate evaluation.

        The labeler's default temperature is tuned for sampling diversity
        (non-zero, so confidence estimates have signal). The refinement gate
        needs the opposite: measure prompt quality, not sampling variance.
        So we keep a separate endpoint at rl_config.eval_temperature (0.0 by
        default) and re-use it across cycles.
        """
        if self._eval_endpoint is not None:
            return self._eval_endpoint

        if not self.config.labeling_models:
            return None

        try:
            from potato.ai.ai_endpoint import AIEndpointFactory
        except Exception as e:
            logger.debug(f"[Refinement-Validated] eval endpoint factory unavailable: {e}")
            return None

        eval_temp = self.config.refinement_loop.eval_temperature
        for model_config in self.config.labeling_models:
            try:
                endpoint_config = model_config.to_endpoint_config(
                    temperature_override=eval_temp
                )
                endpoint = AIEndpointFactory.create_endpoint(endpoint_config)
                if endpoint:
                    self._eval_endpoint = endpoint
                    logger.info(
                        f"[Refinement-Validated] eval endpoint: "
                        f"{model_config.endpoint_type}/{model_config.model} "
                        f"(temperature={eval_temp})"
                    )
                    return endpoint
            except Exception as e:
                logger.debug(f"[Refinement-Validated] eval endpoint build failed for {model_config.model}: {e}")
                continue
        return None

    def _label_with_candidate(
        self, instance_id: str, text: str, candidate_prompt: str
    ) -> Optional[str]:
        """Single labeling call using a candidate prompt (no sampling diversity).

        Used by CandidateEvaluator. Routes to the dedicated eval endpoint
        (low/zero temperature) so the validation gate measures prompt quality
        rather than sampling variance.
        """
        schemes = self.app_config.get('annotation_schemes', [])
        schema_name = schemes[0].get('name', 'default') if schemes else 'default'

        try:
            endpoint = self._get_eval_endpoint()
            if endpoint is None:
                # Fall back to the labeler endpoint if the eval endpoint can't be
                # built (e.g. during tests where AIEndpointFactory is mocked).
                endpoint = self.llm_labeling_thread._get_endpoint()
            if endpoint is None:
                return None

            labels = [l['name'] if isinstance(l, dict) else l for l in schemes[0].get('labels', [])]
            full_prompt = (
                f"{candidate_prompt}\n\n"
                f"Text to label:\n{text}\n\n"
                f"Available labels: {labels}\n\n"
                f'Respond with JSON: {{"label": "<your label>"}}'
            )

            from pydantic import BaseModel

            class LabelOnly(BaseModel):
                label: str = ""

            response = endpoint.query(full_prompt, LabelOnly)
            if isinstance(response, str):
                # OpenAI, Anthropic and vLLM return the reply text; it used to
                # fall through to None, so every candidate scored 0.
                from potato.ai.ai_endpoint import parse_llm_json
                parsed = parse_llm_json(response)
                response = parsed if 'label' in parsed else {
                    'label': str(parsed.get('response', ''))}
            if isinstance(response, dict):
                return str(response.get('label', '')).strip() or None
            elif hasattr(response, 'label'):
                return response.label
            return None
        except Exception as e:
            logger.debug(f"[CandidateEval] label_fn failed for {instance_id}: {e}")
            return None

    def _build_eval_prompt_for_candidate(self, candidate, current_prompt: str) -> str:
        """Given a candidate, construct the full prompt used for eval.

        PROMPT_EDIT: the candidate payload contains the new_prompt_text.
        ICL_EXAMPLE: inject the candidate example into the current prompt's
          ## Examples section.
        """
        from .refinement.base import CandidateKind

        if candidate.kind == CandidateKind.PROMPT_EDIT:
            return candidate.payload.get('new_prompt_text', current_prompt)

        if candidate.kind == CandidateKind.ICL_EXAMPLE:
            # Inject the single example into the current prompt
            example_text = candidate.payload.get('text', '')
            example_label = candidate.payload.get('label', '')
            from .llm_labeler import format_icl_section
            example_section = format_icl_section(
                [{'text': example_text[:200], 'label': example_label}])
            return current_prompt + "\n\n" + example_section

        if candidate.kind == CandidateKind.PRINCIPLE:
            return current_prompt + f"\n\nKey principle: {candidate.payload}\n"

        return current_prompt

    def _apply_refinement_candidate(self, candidate, gain: float) -> None:
        """Commit a candidate: either create a new prompt version or add to ICL library."""
        from .refinement.base import CandidateKind
        from .refinement.icl_library import ICLEntry

        old_version = self.current_prompt_version

        if candidate.kind == CandidateKind.PROMPT_EDIT:
            new_prompt_text = candidate.payload.get('new_prompt_text', '')
            if new_prompt_text:
                new_pv = self.create_prompt_version(
                    new_prompt_text,
                    created_by='validated_refinement',
                    source_description=(
                        f"{candidate.proposed_by}: +{gain:.3f} val accuracy"
                    ),
                )
                logger.info(f"[Refinement-Validated] Created prompt v{new_pv.version}")
                # Trigger re-annotation of low-confidence instances
                self._trigger_reannotation(old_version)

        elif candidate.kind == CandidateKind.ICL_EXAMPLE:
            lib = self._get_icl_library()
            payload = candidate.payload
            entry = ICLEntry(
                instance_id=payload['instance_id'],
                text=payload.get('text', ''),
                label=payload.get('label', ''),
                principle=payload.get('principle', ''),
                added_at_cycle=self.refinement_loop.cycle_count + 1,
                val_accuracy_gain=gain,
            )
            lib.add(entry)
            logger.info(f"[Refinement-Validated] Added ICL example {entry.instance_id}")
            # Also bump prompt version to trigger re-annotation
            # (ICL is effectively a new prompt since labeler injects examples)
            current = self.get_current_prompt_text()
            new_pv = self.create_prompt_version(
                current,
                created_by='validated_refinement_icl',
                source_description=(
                    f"ICL example added: {entry.instance_id} (+{gain:.3f} val accuracy)"
                ),
            )
            # Trigger re-annotation to apply new ICL library
            self._trigger_reannotation(old_version)

        elif candidate.kind == CandidateKind.PRINCIPLE:
            current = self.get_current_prompt_text()
            new_prompt = current + f"\n\nKey principle: {candidate.payload}\n"
            new_pv = self.create_prompt_version(
                new_prompt,
                created_by='validated_refinement_principle',
                source_description=f"Principle added (+{gain:.3f} val accuracy)",
            )
            self._trigger_reannotation(old_version)

    def _handle_refinement_failure(self, strategy_name: str, reason: str) -> None:
        """Track a failed refinement cycle; stop after max consecutive failures."""
        if not hasattr(self, '_refinement_consecutive_failures'):
            self._refinement_consecutive_failures = 0
        self._refinement_consecutive_failures += 1

        max_failures = self.config.refinement_loop.max_consecutive_failures
        if self._refinement_consecutive_failures >= max_failures:
            logger.warning(
                f"[Refinement-Validated] {strategy_name} failed "
                f"{self._refinement_consecutive_failures} consecutive cycles "
                f"(reason: {reason}); stopping refinement until more disagreements arrive"
            )
            # Stop the loop; it will be reset when new disagreements accumulate
            # (handled by the trigger_interval mechanism in refinement_loop)
            self.refinement_loop._stop(
                f"Validation failed {self._refinement_consecutive_failures} times"
            )

    def _queue_refinement_for_approval(self, ref_result) -> None:
        """Store a validated refinement candidate awaiting admin approval."""
        if not hasattr(self, '_pending_refinements'):
            self._pending_refinements = []
        self._pending_refinements.append(ref_result.to_dict())

    def _log_refinement_cycle(self, ref_result) -> None:
        """Append a cycle result to the persistent refinement log."""
        if not hasattr(self, '_refinement_log'):
            self._refinement_log = []
        self._refinement_log.append(ref_result.to_dict())

    def get_refinement_log(self) -> List[Dict[str, Any]]:
        """Return full log of all refinement cycles (including dry-run results)."""
        return getattr(self, '_refinement_log', [])

    def get_pending_refinements(self) -> List[Dict[str, Any]]:
        """Return candidates awaiting admin approval."""
        return getattr(self, '_pending_refinements', [])

    def approve_pending_refinement(self, index: int) -> Dict[str, Any]:
        """Apply a pending refinement by index. Returns {success, message}."""
        pending = getattr(self, '_pending_refinements', [])
        if index < 0 or index >= len(pending):
            return {'success': False, 'error': 'Invalid index'}

        item = pending.pop(index)
        # Reconstruct a candidate from the stored dict
        from .refinement.base import CandidateKind, RefinementCandidate

        cand_dict = item.get('applied_candidate')
        if not cand_dict:
            return {'success': False, 'error': 'No candidate in pending item'}

        cand = RefinementCandidate(
            kind=CandidateKind(cand_dict['kind']),
            payload=cand_dict['payload'],
            target_pattern=cand_dict.get('target_pattern'),
            proposed_by=cand_dict.get('proposed_by', ''),
            rationale=cand_dict.get('rationale', ''),
        )
        gain = (
            max(item.get('val_candidate_accuracies', {}).values())
            - item.get('val_baseline_accuracy', 0.0)
            if item.get('val_candidate_accuracies') else 0.0
        )
        self._apply_refinement_candidate(cand, gain)
        self._save_state()
        return {'success': True, 'applied': cand_dict}

    def reject_pending_refinement(self, index: int) -> Dict[str, Any]:
        """Reject a pending refinement by index."""
        pending = getattr(self, '_pending_refinements', [])
        if index < 0 or index >= len(pending):
            return {'success': False, 'error': 'Invalid index'}
        item = pending.pop(index)
        return {'success': True, 'rejected': item.get('applied_candidate')}

    def get_refinement_status(self) -> Dict[str, Any]:
        """Get the refinement loop status."""
        if not self.config.refinement_loop.enabled:
            return {'enabled': False}

        return self.refinement_loop.get_status()

    # === Labeling Functions ===

    def get_labeling_function_status(self) -> Dict[str, Any]:
        """Get labeling function statistics."""
        if not self.config.labeling_functions.enabled:
            return {'enabled': False}

        return self.labeling_function_manager.get_stats()

    def extract_labeling_functions(self) -> Dict[str, Any]:
        """Extract labeling functions from high-confidence predictions.

        Returns:
            Dict with success status and extracted function count.
        """
        if not self.config.labeling_functions.enabled:
            return {'success': False, 'error': 'Labeling functions not enabled'}

        min_conf = self.config.labeling_functions.min_confidence

        # Build prediction list from stored predictions
        pred_list = []
        with self._lock:
            for instance_id, schemas in self.predictions.items():
                for schema_name, pred in schemas.items():
                    if pred.confidence_score >= min_conf:
                        pred_list.append({
                            'instance_id': instance_id,
                            'text': self._get_instance_text(instance_id),
                            'predicted_label': str(pred.predicted_label),
                            'confidence': pred.confidence_score,
                            'reasoning': pred.reasoning,
                        })

        if not pred_list:
            return {
                'success': True,
                'extracted': 0,
                'message': 'No high-confidence predictions available',
            }

        new_fns = self.labeling_function_manager.extract_functions(pred_list)

        return {
            'success': True,
            'extracted': len(new_fns),
            'total': len(self.labeling_function_manager.get_all_functions()),
            'functions': [f.to_dict() for f in new_fns],
        }

    def _maybe_extract_labeling_functions(self) -> None:
        """Check if auto-extraction should trigger after labeling."""
        lf_config = self.config.labeling_functions
        if not lf_config.enabled or not lf_config.auto_extract:
            return

        # Auto-extract every 100 new LLM labels if we have enough data
        with self._lock:
            total_predictions = sum(
                1 for schemas in self.predictions.values()
                for pred in schemas.values()
                if pred.confidence_score >= lf_config.min_confidence
            )

        mgr = self.labeling_function_manager
        existing = len(mgr.get_all_functions())

        # Extract when we have enough new data and don't already have many functions
        if total_predictions >= 20 and existing < lf_config.max_functions:
            # Only extract if we have significantly more predictions than functions
            if total_predictions >= (existing + 1) * 10:
                thread = threading.Thread(
                    target=self._run_labeling_function_extraction,
                    name="LabelingFunctionExtractionThread",
                    daemon=True,
                )
                thread.start()

    def _run_labeling_function_extraction(self) -> None:
        """Run labeling function extraction in a background thread."""
        try:
            self.extract_labeling_functions()
        except Exception as e:
            logger.error(f"Background labeling function extraction failed: {e}")

    # === Phase Control ===

    def get_current_phase(self) -> SoloPhase:
        """Get the current workflow phase."""
        return self.phase_controller.get_current_phase()

    def advance_to_phase(
        self,
        phase: SoloPhase,
        reason: str = "",
        force: bool = False
    ) -> bool:
        """
        Transition to a specific phase.

        Args:
            phase: Target phase
            reason: Reason for transition
            force: Allow invalid transitions

        Returns:
            True if transition successful
        """
        old_phase = self.phase_controller.get_current_phase()
        result = self.phase_controller.transition_to(phase, reason=reason, force=force)
        if result:
            logger.info(
                f"[Phase Transition] {old_phase.name} -> {phase.name}"
                f"{' (forced)' if force else ''}"
                f"{f' reason: {reason}' if reason else ''}"
            )
            if phase in (SoloPhase.PARALLEL_ANNOTATION, SoloPhase.ACTIVE_ANNOTATION):
                self.start_background_labeling()
            elif phase in (SoloPhase.EDGE_CASE_LABELING, SoloPhase.PROMPT_VALIDATION):
                # Warm up predictions early: the annotator spends 30-60s on edge
                # cases, so pre-labeling the real dataset now means the first
                # instances they see in PARALLEL_ANNOTATION already have LLM
                # suggestions instead of a cold-start wait. The prompt is stable
                # by this point; any later prompt change triggers re-annotation.
                # start_background_labeling() is idempotent, so the subsequent
                # PARALLEL_ANNOTATION call is a harmless no-op.
                self.start_background_labeling()
        else:
            logger.warning(
                f"[Phase Transition] FAILED: {old_phase.name} -> {phase.name}"
            )
        return result

    def advance_to_next_phase(self, reason: str = "") -> bool:
        """Advance to the next logical phase."""
        return self.phase_controller.advance_to_next_phase(reason=reason)

    # === Prompt Management ===

    def get_current_prompt(self) -> Optional[PromptVersion]:
        """Get the current prompt version."""
        with self._lock:
            if not self.prompt_versions:
                return None
            return self.prompt_versions[self.current_prompt_version - 1]

    def get_prompt_version(self, version: int) -> Optional[PromptVersion]:
        """Get a specific prompt version."""
        with self._lock:
            if 0 < version <= len(self.prompt_versions):
                return self.prompt_versions[version - 1]
            return None

    def get_all_prompt_versions(self) -> List[PromptVersion]:
        """Get all prompt versions."""
        with self._lock:
            return self.prompt_versions.copy()

    def create_prompt_version(
        self,
        prompt_text: str,
        created_by: str,
        source_description: str = ""
    ) -> PromptVersion:
        """
        Create a new prompt version.

        Args:
            prompt_text: The prompt text
            created_by: Who created it ('user', 'llm_synthesis', 'llm_optimization')
            source_description: Description of how it was created

        Returns:
            The new PromptVersion
        """
        with self._lock:
            new_version = len(self.prompt_versions) + 1
            parent = self.current_prompt_version if self.current_prompt_version > 0 else None

            prompt = PromptVersion(
                version=new_version,
                prompt_text=prompt_text,
                created_at=datetime.now(),
                created_by=created_by,
                source_description=source_description,
                parent_version=parent,
            )

            self.prompt_versions.append(prompt)
            self.current_prompt_version = new_version

            # Reset stale reannotation counts so instances can be re-annotated
            # with the improved prompt. Keep counts only for recent prompt versions.
            self._reset_stale_reannotation_counts(new_version)

            # A real change (not the very first version created during
            # Setup) invalidates any comparison a human label made against
            # the old prompt — flag those instances for a fresh pass.
            flagged = 0
            if parent is not None:
                flagged = self._flag_relabel_after_prompt_change()

            self._save_state()

            logger.info(
                f"Created prompt version {new_version} by {created_by}"
                + (f" ({flagged} instance(s) flagged for relabel)" if flagged else "")
            )
            return prompt

    def _flag_relabel_after_prompt_change(self) -> int:
        """After the prompt changes, resurface every instance a human
        already labeled so it gets a fresh pass under the new prompt.

        A human label made against an old prompt version isn't a fair
        comparison against LLM predictions made under the new one, so:
        - the instance moves from ``human_labeled_ids`` back into the
          available pool (``pending_relabel_ids``), and
        - its cached LLM prediction is dropped so the instance gets a
          fresh prediction under the new prompt too (fair "both sides
          under the same prompt" comparison), and the on-demand
          suggestion path picks it up automatically.

        Idempotent-ish: only newly-labeled instances (not already
        pending) are added, so calling this repeatedly across several
        prompt edits accumulates rather than double-counts.

        Returns the number of instances newly flagged.
        """
        newly_flagged = self.human_labeled_ids - self.pending_relabel_ids
        if not newly_flagged:
            return 0

        self.pending_relabel_ids |= newly_flagged
        self.relabel_wave_size += len(newly_flagged)
        self.human_labeled_ids -= newly_flagged
        for user_set in self._labeled_by_user.values():
            user_set -= newly_flagged
        for instance_id in newly_flagged:
            self.llm_labeled_ids.discard(instance_id)
            dropped = self.predictions.pop(instance_id, None) or {}
            # The comparison made under the old prompt leaves the overall
            # totals with its prediction. Left in, the relabel under the new
            # prompt counted as a second comparison of the same item, and a
            # relabel that now agreed stayed in disagreement_ids.
            # _per_version_agreement keeps the old version's history.
            for schema_name, pred in dropped.items():
                if pred.human_label is None:
                    continue
                self.agreement_metrics.total_compared -= 1
                if pred.agrees_with_human:
                    self.agreement_metrics.agreements -= 1
                else:
                    self.agreement_metrics.disagreements -= 1
                self.validation_tracker.retract_comparison(instance_id, schema_name)
            if dropped:
                self.agreement_metrics.update_rate()
            self.disagreement_ids.discard(instance_id)

        logger.info(
            f"[Relabel] Prompt changed — flagged {len(newly_flagged)} "
            f"previously-labeled instance(s) for relabel under prompt "
            f"version {self.current_prompt_version}"
        )
        return len(newly_flagged)

    def get_relabel_progress(self) -> Dict[str, Any]:
        """Progress of the current relabel wave (instances flagged after
        the prompt last changed). ``total`` is 0 when nothing is pending —
        i.e. there has never been a prompt change with prior human labels,
        or the wave already completed and a new one hasn't started."""
        with self._lock:
            pending = len(self.pending_relabel_ids)
            total = self.relabel_wave_size
            done = max(total - pending, 0)
            return {
                'pending': pending,
                'total': total,
                'done': done,
                'percent_complete': round((done / total * 100), 1) if total else 100.0,
            }

    def get_current_version_agreement(self) -> Dict[str, Any]:
        """Agreement rate scoped to the *current* prompt version only —
        unlike ``agreement_metrics`` (lifetime-cumulative across every
        prompt version ever used), this is what "the agreement rate under
        the prompt I'm looking at right now" actually means. Backs the
        "Refresh Agreement" control."""
        with self._lock:
            stats = self._per_version_agreement.get(self.current_prompt_version, {})
            compared = stats.get('compared', 0)
            agreements = stats.get('agreements', 0)
            return {
                'prompt_version': self.current_prompt_version,
                'compared': compared,
                'agreements': agreements,
                'agreement_rate': (agreements / compared) if compared else None,
                'pending_relabel': len(self.pending_relabel_ids),
            }

    def _reset_stale_reannotation_counts(self, current_version: int) -> None:
        """Reset reannotation counts for instances not recently re-annotated.

        Keeps counts only for instances whose last reannotation was within
        the last 2 prompt versions. This prevents instances from being
        permanently excluded from re-annotation after prompt improvements.
        """
        if not self._reannotation_counts:
            return

        stale_ids = []
        for instance_id in self._reannotation_counts:
            # Check if this instance's prediction is from a recent prompt version
            if instance_id in self.predictions:
                for schema_preds in self.predictions[instance_id].values():
                    if current_version - schema_preds.prompt_version > 2:
                        stale_ids.append(instance_id)
                        break
            else:
                stale_ids.append(instance_id)

        for instance_id in stale_ids:
            del self._reannotation_counts[instance_id]

        if stale_ids:
            logger.debug(
                f"Reset reannotation counts for {len(stale_ids)} stale instances"
            )

    def update_prompt(
        self,
        prompt_text: str,
        source: str,
        source_description: str = ""
    ) -> PromptVersion:
        """
        Update the prompt by creating a new version.

        This is a convenience method that wraps create_prompt_version.
        """
        return self.create_prompt_version(prompt_text, source, source_description)

    def set_task_description(self, description: str) -> None:
        """Set the task description for prompt synthesis."""
        with self._lock:
            self.task_description = description
            self._save_state()

    def get_task_description(self) -> str:
        """Get the task description."""
        with self._lock:
            return self.task_description

    # === LLM Prediction Management ===

    def set_llm_prediction(
        self,
        instance_id: str,
        schema_name: str,
        prediction: LLMPrediction
    ) -> None:
        """
        Store an LLM prediction for an instance.

        Args:
            instance_id: The instance ID
            schema_name: The annotation schema name
            prediction: The LLM prediction
        """
        with self._lock:
            if instance_id not in self.predictions:
                self.predictions[instance_id] = {}
            previous = self.predictions[instance_id].get(schema_name)
            self.predictions[instance_id][schema_name] = prediction
            self.llm_labeled_ids.add(instance_id)
            if previous is not None and previous is not prediction:
                self._retract_comparison(instance_id, schema_name, previous)

            # Track confidence history for cartography
            if instance_id not in self.confidence_history:
                self.confidence_history[instance_id] = []
            self.confidence_history[instance_id].append(
                (prediction.prompt_version, prediction.confidence_score)
            )
            # A human label submitted before this prediction existed is
            # compared now. Only for an instance still counted as labeled:
            # one flagged for relabel (after a prompt change) waits for the
            # human's fresh answer instead.
            waiting = self._uncompared_human_labels.get(instance_id, {}).pop(
                schema_name, None)
            if not self._uncompared_human_labels.get(instance_id, True):
                self._uncompared_human_labels.pop(instance_id, None)
            # The same instance can be labeled twice under one prompt (the
            # annotate page's prefetch, the compare-on-submit call and the
            # background thread can overlap). A duplicate that lands after
            # the human's answer was compared replaced that prediction and
            # erased the comparison above; carry the answer over and compare
            # it against the new prediction instead. A prediction from a
            # newer prompt version is a real re-annotation and is left to
            # the relabel flow.
            if (waiting is None and previous is not None
                    and previous is not prediction
                    and previous.human_label is not None
                    and prediction.human_label is None
                    and previous.prompt_version == prediction.prompt_version):
                owner = next((u for u, ids in self._labeled_by_user.items()
                              if instance_id in ids), 'anonymous')
                waiting = {'label': previous.human_label, 'user_id': owner,
                           'suggestion_visible': None}
        if waiting is not None and instance_id in self.human_labeled_ids:
            self.record_human_label(
                instance_id, schema_name, waiting['label'],
                waiting.get('user_id', 'anonymous'),
                suggestion_visible=waiting.get('suggestion_visible'))
        from potato.labeling_engine.integration.mirror import mirror
        mirror("solo_mode", prediction.model_name, prediction.prompt_version, instance_id,
               schema_name, prediction.predicted_label, prediction.confidence_score)

    def _retract_comparison(self, instance_id: str, schema_name: str,
                            previous: LLMPrediction) -> None:
        """Take a replaced prediction's comparison out of every count.

        One (instance, schema) is one comparison. A re-annotated prediction
        arrives without the human label, so it was compared again (here or on
        the human's next save) and the item counted twice towards the gate's
        minimum sample, with both its old and new verdicts in the rate.
        """
        if previous.human_label is None or previous.agrees_with_human is None:
            return
        metrics = self.agreement_metrics
        metrics.total_compared = max(0, metrics.total_compared - 1)
        if previous.agrees_with_human:
            metrics.agreements = max(0, metrics.agreements - 1)
        else:
            metrics.disagreements = max(0, metrics.disagreements - 1)
        metrics.update_rate()
        stats = self._per_version_agreement.get(previous.prompt_version)
        if stats:
            stats['compared'] = max(0, stats['compared'] - 1)
            if previous.agrees_with_human:
                stats['agreements'] = max(0, stats['agreements'] - 1)
        self.validation_tracker.retract_comparison(instance_id, schema_name)
        self._refresh_disagreement(instance_id)

    def get_llm_prediction(
        self,
        instance_id: str,
        schema_name: str
    ) -> Optional[LLMPrediction]:
        """Get the LLM prediction for an instance and schema."""
        with self._lock:
            if instance_id in self.predictions:
                return self.predictions[instance_id].get(schema_name)
            return None

    def get_all_llm_predictions(self) -> Dict[str, Dict[str, LLMPrediction]]:
        """Get all LLM predictions."""
        with self._lock:
            return {
                iid: {s: p for s, p in schemas.items()}
                for iid, schemas in self.predictions.items()
            }

    def get_predictions_by_confidence(
        self,
        min_confidence: Optional[float] = None,
        max_confidence: Optional[float] = None
    ) -> List[LLMPrediction]:
        """Get predictions filtered by confidence range."""
        with self._lock:
            results = []
            for schemas in self.predictions.values():
                for prediction in schemas.values():
                    conf = prediction.confidence_score
                    if min_confidence is not None and conf < min_confidence:
                        continue
                    if max_confidence is not None and conf > max_confidence:
                        continue
                    results.append(prediction)
            return results

    def get_low_confidence_predictions(self) -> List[LLMPrediction]:
        """Get predictions below the low confidence threshold."""
        return self.get_predictions_by_confidence(
            max_confidence=self.config.thresholds.confidence_low
        )

    # === Human Label Recording ===

    def record_human_label(
        self,
        instance_id: str,
        schema_name: str,
        label: Any,
        user_id: str,
        suggestion_visible: Optional[bool] = None,
        accepted_suggestion: bool = False,
    ) -> Optional[bool]:
        """
        Record a human label and compare with LLM prediction.

        Args:
            instance_id: The instance ID
            schema_name: The annotation schema
            label: The human's label
            user_id: The annotator ID
            suggestion_visible: Whether the LLM's suggestion was on screen
                when the human answered. None (a caller that does not know)
                leaves the comparison out of the blind/shown split.
            accepted_suggestion: The label came from the Accept button.

        Returns:
            True if agrees with LLM, False if disagrees, None if no LLM prediction
        """
        with self._lock:
            self.human_labeled_ids.add(instance_id)
            self._labeled_by_user.setdefault(user_id, set()).add(instance_id)
            self.pending_relabel_ids.discard(instance_id)
            if suggestion_visible:
                self.anchoring.mark_shown(instance_id)

            self.human_label_values.setdefault(instance_id, {})[schema_name] = label

            prediction = self.get_llm_prediction(instance_id, schema_name)
            if prediction is None:
                # No LLM label yet: keep the human's answer (and persist it)
                # so set_llm_prediction() can compare it the moment one
                # lands, instead of the comparison silently never happening.
                self._uncompared_human_labels.setdefault(instance_id, {})[
                    schema_name] = {
                        'label': label, 'user_id': user_id,
                        'suggestion_visible': suggestion_visible,
                    }
                self._save_state()
                return None
            self._uncompared_human_labels.get(instance_id, {}).pop(
                schema_name, None)

            # Detect a re-submission of the same (instance, schema): the
            # prediction already carries a human_label. Double-submits (double
            # click, Accept+Enter, back-button resubmit) must NOT double-count
            # agreement metrics or the confusion matrix.
            already_counted = prediction.human_label is not None
            previous_agrees = prediction.agrees_with_human

            prediction.human_label = label
            agrees = self._check_agreement(
                prediction.predicted_label,
                label,
                schema_name
            )
            prediction.agrees_with_human = agrees
            # A fresh label is a fresh decision — any disagreement_resolved
            # flag on this prediction was for whatever label was resolved
            # last time, not this one. Without resetting it, an instance
            # that was ever resolved once becomes permanently invisible to
            # the disagreement system: relabel it later (e.g. via the
            # Codebook tray's stale-review "Go" link) into a *new*
            # disagreement, and check_for_disagreement()/
            # get_pending_disagreements() both keep reporting "resolved"
            # for a decision that was never actually looked at — the
            # workflow never routes the human to it, and the resulting
            # disagreement effectively vanishes.
            #
            # Exception: re-confirming the EXACT SAME resolution isn't a
            # fresh decision at all — it's the same instance surfacing
            # again through an unrelated path (most commonly the
            # codebook-review stale-worklist re-serving it right after it
            # was just resolved). Unconditionally resetting here would
            # immediately re-flag it as a brand-new pending disagreement
            # and bounce the human straight back to /disagreements for
            # something they just decided a moment ago.
            reconfirms_same_resolution = (
                prediction.disagreement_resolved
                and prediction.resolution_label is not None
                and str(prediction.resolution_label) == str(label)
            )
            if not reconfirms_same_resolution:
                prediction.disagreement_resolved = False

            pv = prediction.prompt_version

            if not already_counted:
                # Update agreement metrics (once per instance/schema)
                self.agreement_metrics.total_compared += 1
                if agrees:
                    self.agreement_metrics.agreements += 1
                else:
                    self.agreement_metrics.disagreements += 1
                    self.disagreement_ids.add(instance_id)
                self.agreement_metrics.update_rate()

                # Track per-prompt-version agreement
                if pv not in self._per_version_agreement:
                    self._per_version_agreement[pv] = {'compared': 0, 'agreements': 0}
                self._per_version_agreement[pv]['compared'] += 1
                if agrees:
                    self._per_version_agreement[pv]['agreements'] += 1

                # Feed the validation tracker for confusion matrix / pattern analysis
                self.validation_tracker.record_comparison(
                    instance_id=instance_id,
                    human_label=label,
                    llm_label=prediction.predicted_label,
                    schema_name=schema_name,
                    agrees=agrees,
                )
                if suggestion_visible is not None:
                    self.anchoring.record(
                        f"{instance_id}:{schema_name}", agrees,
                        shown=suggestion_visible,
                        accepted=accepted_suggestion)
            else:
                # Re-label of an already-counted instance: the newest label
                # replaces the old one in every count. Only the disagreement
                # set used to follow it, so a corrected label left the rate
                # (and the gate that ends human annotation) at the old value.
                self._refresh_disagreement(instance_id)
                if previous_agrees is not None and previous_agrees != agrees:
                    step = 1 if agrees else -1
                    self.agreement_metrics.agreements += step
                    self.agreement_metrics.disagreements -= step
                    self.agreement_metrics.update_rate()
                    if pv in self._per_version_agreement:
                        self._per_version_agreement[pv]['agreements'] += step
                self.validation_tracker.retract_comparison(instance_id, schema_name)
                self.validation_tracker.record_comparison(
                    instance_id=instance_id,
                    human_label=label,
                    llm_label=prediction.predicted_label,
                    schema_name=schema_name,
                    agrees=agrees,
                )

            human_count = len(self.human_labeled_ids)
            pv_stats = self._per_version_agreement.get(pv, {})
            pv_rate = (pv_stats['agreements'] / pv_stats['compared']
                       if pv_stats.get('compared', 0) > 0 else 0)
            if human_count % 5 == 0 or not agrees:
                logger.info(
                    f"[Human Label] #{human_count} {instance_id}: "
                    f"human={label}, llm={prediction.predicted_label}, "
                    f"{'AGREE' if agrees else 'DISAGREE'} "
                    f"(overall={self.agreement_metrics.agreement_rate:.3f}, "
                    f"prompt_v{pv}={pv_rate:.3f} [{pv_stats.get('compared',0)}], "
                    f"total_compared={self.agreement_metrics.total_compared})"
                )

            self._save_state()
            return agrees

    def _check_agreement(
        self,
        llm_label: Any,
        human_label: Any,
        schema_name: str
    ) -> bool:
        """
        Check if LLM and human labels agree.

        The agreement check depends on the annotation type.
        """
        # Get annotation type for this schema
        annotation_type = self._get_annotation_type(schema_name)

        if annotation_type in ('radio', 'select'):
            # Exact match for categorical
            return str(llm_label) == str(human_label)

        elif annotation_type == 'likert':
            # Within tolerance for likert scales
            try:
                tolerance = self.config.thresholds.likert_tolerance
                return abs(int(llm_label) - int(human_label)) <= tolerance
            except (ValueError, TypeError):
                return str(llm_label) == str(human_label)

        elif annotation_type == 'multiselect':
            # Jaccard similarity for multiselect. Labels can arrive as a JSON
            # array string (from the solo UI), a comma string, a list, or a
            # single value; normalize to a set so we never treat a string as a
            # set of characters.
            threshold = self.config.thresholds.multiselect_jaccard_threshold
            llm_set = self._to_label_set(llm_label)
            human_set = self._to_label_set(human_label)

            if not llm_set and not human_set:
                return True

            intersection = len(llm_set & human_set)
            union = len(llm_set | human_set)
            jaccard = intersection / union if union > 0 else 0
            return jaccard >= threshold

        elif annotation_type in ('text', 'textbox'):
            # Free-text: normalized exact match. (The registry type is 'text';
            # 'textbox' kept as an alias.)
            return str(llm_label).strip().lower() == str(human_label).strip().lower()

        elif annotation_type == 'span':
            # Character-overlap agreement for spans (same label). Labels are JSON
            # arrays of {start, end, label}. Agree if the same-label overlap
            # covers at least span_overlap_threshold of the human span length.
            threshold = self.config.thresholds.span_overlap_threshold
            return self._spans_agree(human_label, llm_label, threshold)

        else:
            # Default to exact match
            return str(llm_label) == str(human_label)

    @staticmethod
    def _to_label_set(label: Any) -> set:
        """Normalize a multiselect label into a set of label strings.

        Accepts a list/set, a JSON array string (``["a","b"]``), a
        comma-separated string, or a single value. Never iterates a plain
        string into a set of characters.
        """
        if label is None:
            return set()
        if isinstance(label, (list, set, tuple)):
            return {str(x) for x in label}
        if isinstance(label, str):
            s = label.strip()
            if not s:
                return set()
            if s.startswith('[') and s.endswith(']'):
                try:
                    import json as _json
                    parsed = _json.loads(s)
                    if isinstance(parsed, list):
                        return {str(x) for x in parsed}
                except (ValueError, TypeError):
                    pass
            if ',' in s:
                return {p.strip() for p in s.split(',') if p.strip()}
            return {s}
        return {str(label)}

    @staticmethod
    def _parse_spans(label: Any) -> List[Dict[str, Any]]:
        """Parse a span annotation (JSON array string or list) into a list of
        {start, end, label} dicts. Invalid input -> []."""
        if isinstance(label, list):
            raw = label
        elif isinstance(label, str):
            s = label.strip()
            if not s:
                return []
            try:
                raw = json.loads(s)
            except (ValueError, TypeError):
                return []
        else:
            return []
        out = []
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict) and 'start' in item and 'end' in item:
                    try:
                        out.append({
                            'start': int(item['start']),
                            'end': int(item['end']),
                            'label': str(item.get('label', '')),
                        })
                    except (ValueError, TypeError):
                        continue
        return out

    def _spans_agree(self, human_label: Any, llm_label: Any,
                     threshold: float) -> bool:
        """Char-overlap agreement between two span sets (matched by label)."""
        hs = self._parse_spans(human_label)
        ls = self._parse_spans(llm_label)
        if not hs and not ls:
            return True
        if not hs or not ls:
            return False
        # Covered characters per label, as sets: summing span-by-span
        # overlaps counted a character twice when two LLM spans covered it,
        # so a human span half covered by a duplicated LLM span read as fully
        # covered.
        def chars(spans):
            out: Dict[str, set] = defaultdict(set)
            for sp in spans:
                out[sp['label']].update(range(int(sp['start']), int(sp['end'])))
            return out

        human, llm = chars(hs), chars(ls)
        total_human = sum(len(c) for c in human.values())
        if total_human == 0:
            return False
        overlap = sum(len(c & llm.get(label, set())) for label, c in human.items())
        return (overlap / total_human) >= threshold

    def _get_annotation_type(self, schema_name: str) -> str:
        """Get the annotation type for a schema."""
        schemes = self.app_config.get('annotation_schemes', [])
        for scheme in schemes:
            if scheme.get('name') == schema_name:
                return scheme.get('annotation_type', 'radio')
        return 'radio'

    def _retroactive_compare(self, instance_id: str, schema_name: str) -> None:
        """Compare an LLM prediction against an existing human label.

        Called when the LLM labels an instance that a human already annotated.
        This ensures agreement metrics are updated regardless of annotation order.
        """
        with self._lock:
            if instance_id not in self.human_labeled_ids:
                return

            prediction = self.get_llm_prediction(instance_id, schema_name)
            if prediction is None or prediction.human_label is not None:
                return  # No prediction or already compared

            human_label = self._get_stored_human_label(instance_id, schema_name)
            if human_label is None:
                return

            prediction.human_label = human_label
            agrees = self._check_agreement(
                prediction.predicted_label, human_label, schema_name
            )
            prediction.agrees_with_human = agrees

            self.agreement_metrics.total_compared += 1
            if agrees:
                self.agreement_metrics.agreements += 1
            else:
                self.agreement_metrics.disagreements += 1
                self.disagreement_ids.add(instance_id)
            self.agreement_metrics.update_rate()

            # Track per-prompt-version agreement
            pv = prediction.prompt_version
            if pv not in self._per_version_agreement:
                self._per_version_agreement[pv] = {'compared': 0, 'agreements': 0}
            self._per_version_agreement[pv]['compared'] += 1
            if agrees:
                self._per_version_agreement[pv]['agreements'] += 1

            # Feed the validation tracker for confusion matrix / pattern analysis
            self.validation_tracker.record_comparison(
                instance_id=instance_id,
                human_label=human_label,
                llm_label=prediction.predicted_label,
                schema_name=schema_name,
                agrees=agrees,
            )

            # The LLM labelled this after the human did, so the human answered
            # without this suggestion. They may still have seen an earlier
            # prompt version's suggestion for the same item.
            self.anchoring.record(
                f"{instance_id}:{schema_name}", agrees,
                shown=self.anchoring.was_shown(instance_id))

            logger.debug(
                f"Retroactive comparison for {instance_id}: "
                f"llm={prediction.predicted_label}, human={human_label}, "
                f"agrees={agrees}, prompt_v{pv}"
            )

    def _version_rate(self, prompt_version) -> Optional[float]:
        """Agreement on comparisons made under one prompt version, or None
        before there are any."""
        stats = self._per_version_agreement.get(prompt_version) or {}
        compared = stats.get('compared', 0)
        return stats.get('agreements', 0) / compared if compared else None

    def _get_stored_human_label(
        self, instance_id: str, schema_name: str
    ) -> Optional[Any]:
        """Look up a human annotation label from the user state manager.

        Returns:
            The human label if found, None otherwise.
        """
        # get_all_user_ids() and get_annotations_for_instance() do not exist;
        # the AttributeError was swallowed, so this always returned None and a
        # human who labelled before the LLM was never compared.
        try:
            from potato.server_utils import annotation_values
            from potato.user_state_management import get_user_state_manager
            usm = get_user_state_manager()
            # Check all users' annotations for this instance
            for user_id in usm.get_user_ids():
                user_state = usm.get_user_state(user_id)
                if user_state is None:
                    continue
                stored = user_state.get_label_annotations(instance_id)
                if not stored:
                    continue
                values = annotation_values.group_by_schema(stored).get(schema_name)
                if not values:
                    continue
                chosen = annotation_values.selected_labels(values)
                if len(chosen) == 1:
                    return chosen[0]
                if chosen:
                    return sorted(chosen)
        except Exception as e:
            logger.debug(f"Could not look up human label for {instance_id}: {e}")
        return None

    def _refresh_disagreement(self, instance_id: str) -> None:
        """An instance is a disagreement while ANY of its schemas disagrees.

        The set is per instance but answers are per (instance, schema): a
        re-saved schema that agreed used to discard the instance even when
        another schema on it still disagreed, while the tracker kept counting
        that disagreement.
        """
        if any(p.agrees_with_human is False
               for p in (self.predictions.get(instance_id) or {}).values()):
            self.disagreement_ids.add(instance_id)
        else:
            self.disagreement_ids.discard(instance_id)

    def _revisit_key(self, instance_id: str) -> str:
        """A disagreement under the LLM's current answer, for re-review once."""
        versions = sorted(str(p.prompt_version)
                          for p in (self.predictions.get(instance_id) or {}).values())
        return f"{instance_id}@{','.join(versions)}"

    def _disagreements_to_revisit(self, all_ids: Set[str]) -> Set[str]:
        """Disagreements the human has not re-reviewed under the current prompt.

        These are human-labelled by definition, and the pool used to be built
        from the unlabelled items only, so it was always empty and its weight
        went to the other pools. Each is offered once per prompt version: after
        the human has looked again, it comes back only when a new prompt has
        produced a new answer.
        """
        reviewed = getattr(self, '_reviewed_disagreements', set())
        return {iid for iid in self.disagreement_ids
                if iid in all_ids and self._revisit_key(iid) not in reviewed
                and not self._disagreement_resolved_now(iid)}

    def _disagreement_resolved_now(self, instance_id: str) -> bool:
        """True when every disagreeing prediction for the instance was already
        resolved on the disagreement page. Resolving IS the re-review, so it
        is not offered again; a newer prompt's prediction starts unresolved
        and brings it back."""
        preds = [p for p in (self.predictions.get(instance_id) or {}).values()
                 if p.agrees_with_human is False]
        return bool(preds) and all(p.disagreement_resolved for p in preds)

    # === Disagreement Resolution ===

    def get_pending_disagreements(self) -> List[str]:
        """Get instance IDs with unresolved disagreements."""
        with self._lock:
            pending = []
            for instance_id in self.disagreement_ids:
                if instance_id in self.predictions:
                    for prediction in self.predictions[instance_id].values():
                        # Same condition get_disagreement() uses to show one.
                        # A re-labeling pass (e.g. after a refinement cycle)
                        # can swap in a fresh prediction that is unresolved
                        # but no longer disagrees; counting it as pending
                        # while get_disagreement() returns None bounced
                        # /solo/annotate <-> /solo/disagreements forever.
                        if (prediction.agrees_with_human is False
                                and not prediction.disagreement_resolved):
                            pending.append(instance_id)
                            break
            return pending

    def resolve_disagreement(
        self,
        instance_id: str,
        schema_name: str,
        resolution_label: Any,
        resolved_by: str,
        notes: str = ""
    ) -> bool:
        """
        Resolve a human-LLM disagreement.

        Args:
            instance_id: The instance ID
            schema_name: The annotation schema
            resolution_label: The final resolved label
            resolved_by: Who resolved it ('human', 'llm_revision')
            notes: Optional human rationale for the resolution, persisted
                for later codebook-feedback mining (see annotation_notes.py)

        Returns:
            True if resolution was recorded
        """
        with self._lock:
            prediction = self.get_llm_prediction(instance_id, schema_name)
            if prediction is None:
                return False

            prediction.disagreement_resolved = True
            prediction.resolution_label = resolution_label
            llm_label = prediction.predicted_label

            self._save_state()
            logger.info(
                f"Resolved disagreement for {instance_id}:{schema_name} "
                f"(resolved_by={resolved_by})"
            )
            if notes:
                try:
                    from potato.solo_mode import annotation_notes
                    task_dir, project = self._codebook_ids()
                    annotation_notes.save_note(
                        task_dir, project=project, instance_id=instance_id,
                        schema_name=schema_name, note=notes,
                        source='disagreement', actor=resolved_by,
                        label=str(resolution_label)
                        if resolution_label is not None else None)
                    self._maybe_auto_suggest_from_notes()
                except Exception:
                    logger.debug("could not persist disagreement note",
                                 exc_info=True)

            self._teach_codebook_from_resolution(
                instance_id, resolution_label, llm_label, notes, resolved_by)
            return True

    def _teach_codebook_from_resolution(
        self, instance_id: str, resolution_label: Any, llm_label: Any,
        notes: str, actor: str,
    ) -> None:
        """When a human resolves a disagreement with their own (or a third)
        label, that IS a concrete, human-verified example of the correct
        code — and, when the LLM's original guess was a *different* code,
        an equally concrete negative example of that one (exactly the
        "looks like X but is NOT" case ``negative_examples`` exists for,
        see codebook/prompt.py). Written straight into the codebook, no
        separate propose/confirm step: unlike an LLM-authored suggestion,
        there's nothing to double-check here — the human already made
        the call by resolving the disagreement this way. Best-effort and
        silent: a codebook write failure must never break disagreement
        resolution, and this is a no-op wherever the label doesn't match
        an actual code (free-text schemas, codebook disabled, etc).
        """
        if resolution_label is None or llm_label is None:
            return
        if str(resolution_label) == str(llm_label):
            return  # the LLM's own label was accepted -- nothing to correct
        try:
            from potato.server_utils.config_module import get_codebook_mode
            if get_codebook_mode(self.app_config) == 'fixed':
                return

            text = self._get_instance_text(instance_id)
            if not text:
                return
            why = (notes or "").strip() or (
                f"Human corrected the LLM's \"{llm_label}\" prediction "
                f"during disagreement resolution"
            )

            from potato.codebook.codebook import Codebook
            task_dir, project = self._codebook_ids()
            cb = Codebook.load(task_dir, project)
            by_name = {d.get("name"): d for d in cb.details_in_order()}

            target = by_name.get(str(resolution_label))
            if target:
                self._append_codebook_example(
                    task_dir, project, target, "positive_examples",
                    text, why, actor)

            wrong = by_name.get(str(llm_label))
            if wrong:
                self._append_codebook_example(
                    task_dir, project, wrong, "negative_examples",
                    text, why, actor)
        except Exception:
            logger.debug(
                "could not teach codebook from disagreement resolution",
                exc_info=True)

    def _append_codebook_example(
        self, task_dir: str, project: str, code: Dict[str, Any],
        field: str, text: str, why: str, actor: str,
    ) -> None:
        """Append one {text, why} example to a code's positive_examples or
        negative_examples, deduping on exact text so re-resolving the same
        instance doesn't pile up repeats."""
        from potato.codebook.service import update_code_fields
        existing = list(code.get(field) or [])
        norm = text.strip()
        if any((e or {}).get("text", "").strip() == norm for e in existing):
            return
        existing.append({"text": text, "why": why})
        update_code_fields(
            task_dir, code["id"], details={field: existing},
            project=project, actor=actor, actor_kind="human",
            # Accumulating one more worked example from routine
            # disagreement resolution isn't a redefinition of the code —
            # don't bump the (project-wide) revision counter and
            # stale-flag every other already-reviewed instance over it.
            bump_revision=False,
        )

    # === Instance Selection ===

    def get_next_instance_for_human(self, user_id: str) -> Optional[str]:
        """
        Get the next instance for human annotation.

        Uses weighted selection across pools:
        - Low LLM confidence
        - Diversity (embedding clusters)
        - Random sampling
        - Prior disagreements
        - Edge case rules
        - Cartography (high confidence variability)

        Args:
            user_id: The annotator's ID

        Returns:
            Instance ID to annotate, or None if none available
        """
        with self._lock:
            from potato.item_state_management import get_item_state_manager

            try:
                ism = get_item_state_manager()
            except ValueError:
                return None

            # Compute available IDs: all instances minus already human-labeled
            all_ids = set(ism.instance_id_ordering)
            available = all_ids - self.human_labeled_ids

            if not available:
                return None

            # A prompt change flags previously-labeled instances for a
            # relabel pass — surface those before anything else so the
            # per-current-version agreement rate fills in as fast as
            # possible instead of competing with brand-new instances in
            # the normal weighted pools.
            due_for_relabel = self.pending_relabel_ids & available
            if due_for_relabel:
                for iid in ism.instance_id_ordering:
                    if iid in due_for_relabel:
                        return iid
                return next(iter(due_for_relabel))

            # Convert predictions to dict format for refresh_pools
            pred_dicts = {}
            for iid, schemas in self.predictions.items():
                pred_dicts[iid] = {
                    s: p.to_dict() for s, p in schemas.items()
                }
                routed = self._routing_min_confidence.get(iid)
                if routed is not None:
                    for d in pred_dicts[iid].values():
                        d['routing_min_confidence'] = routed

            # Get edge case rule IDs if available
            edge_case_rule_ids = None
            if self._edge_case_rule_manager is not None:
                try:
                    edge_case_rule_ids = self._edge_case_rule_manager.get_rule_instance_ids()
                except Exception:
                    pass

            # Compute cartography scores if history available
            cartography_variability = None
            if self.confidence_history:
                cartography = self.get_cartography_scores()
                if cartography:
                    cartography_variability = {
                        iid: s['variability']
                        for iid, s in cartography.items()
                    }

            revisit = self._disagreements_to_revisit(all_ids)

            # Refresh pools with current data
            self.instance_selector.refresh_pools(
                available_ids=available,
                llm_predictions=pred_dicts,
                disagreement_ids=revisit,
                revisit_ids=revisit,
                confidence_threshold=self.config.thresholds.confidence_low,
                edge_case_rule_ids=edge_case_rule_ids,
                cartography_scores=cartography_variability,
                human_labeled_count=len(self.human_labeled_ids),
            )

            # Select next instance
            chosen = self.instance_selector.select_next(
                available_ids=available | revisit,
                exclude_ids=self.human_labeled_ids - revisit,
            )
            if chosen in revisit:
                self._reviewed_disagreements.add(self._revisit_key(chosen))
            return chosen

    def get_curriculum_status(self) -> Dict[str, Any]:
        """Curriculum stage, counted against the human labels saved so far."""
        with self._lock:
            return self.instance_selector.get_curriculum_status(
                len(self.human_labeled_ids))

    def get_cartography_scores(self) -> Dict[str, Dict[str, float]]:
        """Compute cartography signals for each instance.

        Uses confidence history across prompt versions to identify:
        - Ambiguous instances: high confidence variability
        - Hard instances: consistently low confidence
        - Easy instances: consistently high confidence

        Returns:
            Dict of instance_id -> {variability, mean_confidence}
        """
        import statistics

        with self._lock:
            scores = {}
            for instance_id, history in self.confidence_history.items():
                if not history:
                    continue

                confidences = [conf for _, conf in history]
                mean_conf = statistics.mean(confidences)
                variability = (
                    statistics.stdev(confidences) if len(confidences) > 1 else 0.0
                )

                scores[instance_id] = {
                    'variability': variability,
                    'mean_confidence': mean_conf,
                }
            return scores

    # === Agreement Metrics ===

    def get_agreement_metrics(self) -> AgreementMetrics:
        """Get current agreement metrics."""
        with self._lock:
            return self.agreement_metrics

    def should_end_human_annotation(self) -> bool:
        """
        Check if human annotation should end.

        Returns True when agreement threshold is reached and
        minimum validation sample size is met.
        """
        with self._lock:
            return self._handoff_agreement_reached()

    def _handoff_agreement_reached(self) -> bool:
        """Whether agreement is high enough, on enough items, to hand over.

        Reads blind agreement once there is enough of it (see
        AnchoringTracker.handoff_basis). The minimum sample still applies to
        every comparison, blind or not.
        """
        metrics = self.agreement_metrics
        threshold = self.config.thresholds.end_human_annotation_agreement
        min_sample = self.config.thresholds.minimum_validation_sample
        if metrics.total_compared < min_sample:
            return False
        basis = self.anchoring.handoff_basis(self._blind_items_left())
        if basis == 'waiting':
            return False
        if basis == 'blind':
            return self.anchoring.blind_agreement_rate() >= threshold
        if basis == 'blind_short' and self.anchoring.blind_count() > 0:
            # Fewer blind items exist than the minimum: read the ones there are
            # rather than wait for comparisons that cannot arrive.
            return self.anchoring.blind_agreement_rate() >= threshold
        return metrics.agreement_rate >= threshold

    def _blind_items_left(self) -> Optional[int]:
        """Blind items the human has not labelled yet, i.e. blind comparisons
        still to come from the annotate page. None when the corpus cannot be
        read, which keeps the handoff waiting rather than guessing "none"."""
        try:
            from potato.item_state_management import get_item_state_manager
            ids = get_item_state_manager().instance_id_ordering
        except Exception:
            return None
        return sum(1 for i in ids
                   if i not in self.human_labeled_ids and self.anchoring.is_blind(i))

    def get_anchoring_stats(self) -> Dict[str, Any]:
        """Blind-versus-shown agreement, for the dashboard and the API."""
        with self._lock:
            return self.anchoring.stats(self._blind_items_left())

    def suggestion_visible_before_label(self, instance_id: str) -> bool:
        """Whether the annotate page may show this item's suggestion up front."""
        return not self.anchoring.is_blind(instance_id)

    def check_and_advance_to_autonomous(self) -> bool:
        """
        Atomically check if human annotation should end and advance phase if so.

        This prevents race conditions where multiple requests could both
        check should_end_human_annotation() as True and try to advance.

        Returns:
            True if phase was advanced to AUTONOMOUS_LABELING
        """
        with self._lock:
            if not self._handoff_agreement_reached():
                return False

            # Don't hand the rest of the dataset to the LLM while a
            # disagreement is still sitting unresolved. This catches ones
            # the live annotate-and-submit flow already redirects for,
            # plus a real gap that flow misses: the background labeling
            # thread can retroactively compare an LLM prediction against
            # an instance the human labeled earlier (out of order), find
            # a disagreement, and add it to disagreement_ids — with no
            # HTTP request in flight at that moment to redirect anywhere.
            # Without this check that disagreement would just sit there
            # forever while the workflow sails past it to Complete.
            if self.get_pending_disagreements():
                return False

            # Only the human-annotation phases hand over. From a review or
            # disagreement page the human finishes that first, and past
            # autonomous labelling there is nothing to hand over.
            current_phase = self.phase_controller.get_current_phase()
            if current_phase not in (SoloPhase.PARALLEL_ANNOTATION,
                                     SoloPhase.ACTIVE_ANNOTATION):
                return False

            # Advance atomically. The phase graph forbids a direct
            # PARALLEL_ANNOTATION -> AUTONOMOUS_LABELING jump; it must pass
            # through ACTIVE_ANNOTATION first. Walk the valid path, and never let
            # a phase-graph error bubble up as a 500 on the annotate page.
            try:
                if current_phase == SoloPhase.PARALLEL_ANNOTATION:
                    if not self.phase_controller.transition_to(
                        SoloPhase.ACTIVE_ANNOTATION,
                        reason="Agreement threshold reached"
                    ):
                        return False
                return self.phase_controller.transition_to(
                    SoloPhase.AUTONOMOUS_LABELING,
                    reason="Agreement threshold reached"
                )
            except ValueError as e:
                logger.warning(
                    f"Could not advance to autonomous labeling: {e}"
                )
                return False

    def check_autonomous_readiness(self) -> Dict[str, Any]:
        """Diagnostic sibling of check_and_advance_to_autonomous(): same
        checks, but explains *why* it isn't advancing instead of just
        returning False, and actually advances if everything's clear.

        check_and_advance_to_autonomous() only ever runs from inside
        annotate()'s GET handler — so once there's nothing left to hand
        out, a user sitting on the dashboard has no reason to visit that
        page again, and the check never fires again even if it's only
        blocked on something transient (agreement not yet at threshold,
        a disagreement not yet resolved). This is what the dashboard
        polls instead, so the transition doesn't depend on a page visit
        that stops making sense once annotation looks "done".
        """
        with self._lock:
            phase = self.phase_controller.get_current_phase()
            if phase.value >= SoloPhase.AUTONOMOUS_LABELING.value:
                return {
                    'phase': phase.to_str(), 'applicable': False,
                    'ready': True, 'advanced': False, 'blockers': [],
                }
            if phase not in (SoloPhase.PARALLEL_ANNOTATION, SoloPhase.ACTIVE_ANNOTATION):
                return {
                    'phase': phase.to_str(), 'applicable': False,
                    'ready': False, 'advanced': False, 'blockers': [],
                }

            metrics = self.agreement_metrics
            threshold = self.config.thresholds.end_human_annotation_agreement
            min_sample = self.config.thresholds.minimum_validation_sample

            blockers = []
            if metrics.total_compared < min_sample:
                blockers.append({
                    'type': 'sample_size',
                    'message': f'{metrics.total_compared} of {min_sample} '
                               f'comparisons made so far',
                })
            if (metrics.total_compared >= min_sample
                    and not self._handoff_agreement_reached()):
                blockers.append({
                    'type': 'agreement',
                    'message': f'{metrics.agreement_rate * 100:.0f}% '
                               f'agreement, need {threshold * 100:.0f}%',
                })
            pending = self.get_pending_disagreements()
            if pending:
                blockers.append({
                    'type': 'disagreements',
                    'message': f'{len(pending)} disagreement(s) waiting '
                               f'to be resolved',
                    'count': len(pending),
                })

            if blockers:
                self._check_final_gate()
                return {
                    'phase': phase.to_str(), 'applicable': True,
                    'ready': False, 'advanced': False, 'blockers': blockers,
                    'final_override_required': self.needs_final_override_choice,
                }

        advanced = self.check_and_advance_to_autonomous()
        with self._lock:
            new_phase = self.phase_controller.get_current_phase()
        return {
            'phase': new_phase.to_str(), 'applicable': True,
            'ready': True, 'advanced': advanced, 'blockers': [],
            'final_override_required': False,
        }

    def _check_final_gate(self) -> None:
        """Called whenever agreement is still below threshold with
        nothing left for a human to label under normal selection —
        routes the workflow straight into the override-choice gate
        (proceed anyway, or roll back to a better-performing past
        codebook version) instead of silently stalling forever.
        Idempotent; safe to call from every readiness poll.

        While a codebook-driven relabel sweep is in flight, wait —
        agreement may recover on its own once it finishes, without ever
        needing to gate at all.
        """
        with self._lock:
            phase = self.phase_controller.get_current_phase()
            if phase not in (SoloPhase.PARALLEL_ANNOTATION,
                              SoloPhase.ACTIVE_ANNOTATION):
                return
            if self._codebook_relabel_running:
                return

            if self._handoff_agreement_reached():
                self.needs_final_override_choice = False
                return

            # Still instances left for a normal human pass -- not "the end"
            # yet, so don't gate. Counted the way get_next_instance_for_human
            # serves them (everything the human has not labelled): the
            # stats' `remaining` also drops what the LLM has labelled, so
            # once the background thread had labelled the dataset the gate
            # fired while the human still had items.
            if self._get_total_instance_count() - len(self.human_labeled_ids) > 0:
                return

            self.needs_final_override_choice = True

    def clear_final_gate_flags(self) -> None:
        """Explicitly dismiss the override gate — used by the "proceed
        anyway" override action."""
        with self._lock:
            self.needs_final_override_choice = False

    def restore_codebook_version(
        self, revision: int, actor: str = "human",
    ) -> Dict[str, Any]:
        """Roll the live codebook back to a past snapshot from
        codebook_version_history, then kick off a fresh codebook
        agreement relabel to re-verify that revision's recorded
        agreement still holds (the instance set, or the codebook itself
        since then, may have changed). Only one revision bump (and thus
        one relabel sweep) for the whole restore: every field but the
        last is written with bump_revision=False so intermediate writes
        don't each trigger their own sweep against a half-restored
        codebook. Returns {'ok': bool, 'reason'?: str}.
        """
        with self._lock:
            entry = self.codebook_version_history.get(revision)
            if entry is None:
                return {'ok': False, 'reason': f'no snapshot for revision {revision}'}
            snapshot = entry.get('snapshot') or []
            if not snapshot:
                return {'ok': False, 'reason': 'snapshot is empty'}
            task_dir, project = self._codebook_ids()

        from potato.codebook import update_code_fields
        from potato.codebook.revision import current_revision
        for i, code in enumerate(snapshot):
            code_id = code.get('id')
            if not code_id:
                continue
            details = {k: v for k, v in code.items() if k not in ('id', 'name')}
            try:
                update_code_fields(
                    task_dir, code_id, details=details, project=project,
                    actor=actor, actor_kind='human',
                    bump_revision=(i == len(snapshot) - 1),
                )
            except Exception:
                logger.warning(
                    "restore_codebook_version: failed to restore code %s",
                    code_id, exc_info=True)

        with self._lock:
            self.needs_final_override_choice = False

        # Authoritative, explicit re-verify sweep — not solely relying on
        # the listener chain, since a churn-guard no-op on the last code
        # (nothing textually changed) would mean no revision bump and
        # thus no listener-triggered sweep at all, even though the
        # earlier bump_revision=False writes still need verifying.
        cur = current_revision(task_dir, project)
        threading.Thread(
            target=self._run_codebook_agreement_relabel,
            args=(task_dir, project, cur),
            name="CodebookVersionRestoreRelabelThread", daemon=True).start()
        return {'ok': True, 'revision': cur}

    def _select_stratified_validation_sample(
        self, candidate_ids: List[str], sample_size: int
    ) -> List[str]:
        """Pick a validation sample stratified by the LLM's predicted
        label — roughly equal numbers from every category, chosen
        randomly within each — rather than a plain uniform-random draw.

        A pure random sample over-represents whatever label the LLM
        predicts most often and can end up with zero instances of a rare
        category, so "validation accuracy" ends up mostly measuring
        accuracy on the dominant class. Sampling per category instead
        gives an honest per-category signal, at the cost of slightly
        over-sampling rare categories relative to their true frequency
        (an explicit, worthwhile tradeoff for a QA check)."""
        import random

        if not sample_size or not candidate_ids:
            return []

        by_label: Dict[str, List[str]] = {}
        for instance_id in candidate_ids:
            for prediction in self.predictions.get(instance_id, {}).values():
                by_label.setdefault(
                    str(prediction.predicted_label), []).append(instance_id)
                break  # one schema is enough to bucket by, same as record_validation

        categories = list(by_label.keys())
        if not categories:
            return random.sample(
                candidate_ids, min(sample_size, len(candidate_ids)))

        per_category = max(1, sample_size // len(categories))
        selected: List[str] = []
        for label in categories:
            pool = by_label[label]
            take = min(per_category, len(pool))
            selected.extend(random.sample(pool, take))

        # Small/uneven categories can leave the sample short of quota —
        # top up randomly from whatever's left so the total still lands
        # on sample_size rather than silently under-shooting it.
        if len(selected) < sample_size:
            remaining_pool = [
                iid for iid in candidate_ids if iid not in selected]
            top_up = min(sample_size - len(selected), len(remaining_pool))
            selected.extend(random.sample(remaining_pool, top_up))

        return selected[:sample_size]

    def _finish_autonomous_labeling(self) -> None:
        """Called by the background labeling loop once every instance has
        an LLM label and we're in AUTONOMOUS_LABELING — picks a sample of
        the LLM-only labels (never seen by a human) for final validation,
        and advances the phase. If nothing qualifies (every instance
        already has a human label, so there's nothing LLM-only to check),
        skips straight to COMPLETED instead of landing on an empty
        validation screen.

        Runs on the background labeling thread itself, right before it
        returns — no separate stop/join needed.
        """
        with self._lock:
            if self.phase_controller.get_current_phase() != SoloPhase.AUTONOMOUS_LABELING:
                return  # Already handled (e.g. a concurrent call) or moved on

            llm_only = list(self.llm_labeled_ids - self.human_labeled_ids)
            sample_size = min(
                self.config.thresholds.minimum_validation_sample,
                len(llm_only),
            )
            sample = self._select_stratified_validation_sample(
                llm_only, sample_size)
            self.validation_sample_ids = set(sample)

            if sample:
                self.phase_controller.transition_to(
                    SoloPhase.FINAL_VALIDATION,
                    reason=f"Autonomous labeling complete; {len(sample)} "
                           f"instance(s) sampled for final validation",
                )
                logger.info(
                    f"[Autonomous Labeling] Complete — {len(sample)} "
                    f"instance(s) sampled for final validation"
                )
            else:
                # Nothing LLM-only to check (every instance already has a
                # human label) — pass through final validation (a legal,
                # near-instant hop since there's no sample to show) rather
                # than land on a validation screen with nothing in it.
                self.phase_controller.transition_to(
                    SoloPhase.FINAL_VALIDATION,
                    reason="Autonomous labeling complete; nothing LLM-only to validate",
                )
                self.phase_controller.transition_to(
                    SoloPhase.COMPLETED,
                    reason="No LLM-only labels to validate",
                )
                logger.info(
                    "[Autonomous Labeling] Complete — nothing LLM-only to "
                    "validate, workflow marked complete"
                )

            self._save_state()

    def check_autonomous_labeling_progress(self) -> Dict[str, Any]:
        """Manually check autonomous-labeling progress and finish the
        phase if it's actually done — same effect as the background
        thread noticing on its own, but callable directly (and safe to
        call repeatedly / concurrently with that thread).

        Exists as a safety net for cases where the background thread
        isn't running for any reason (this is also what backs the
        dashboard's "waiting on autonomous labeling" indicator, so the
        user has something concrete instead of a silent wait), and
        restarts it if it should be running but isn't.
        """
        with self._lock:
            phase = self.phase_controller.get_current_phase()
            if phase != SoloPhase.AUTONOMOUS_LABELING:
                return {
                    'phase': phase.to_str(),
                    'in_autonomous_labeling': False,
                    'finished': False,
                }
            total = self._get_total_instance_count()
            remaining = max(0, total - len(self.llm_labeled_ids))
            thread_running = self.is_background_labeling_running()

        if remaining > 0:
            if not thread_running:
                self.start_background_labeling()
            return {
                'phase': phase.to_str(),
                'in_autonomous_labeling': True,
                'finished': False,
                'labeled': total - remaining,
                'remaining': remaining,
                'total': total,
            }

        # Nothing left — finish now rather than waiting for the
        # background thread's own next idle check.
        self._finish_autonomous_labeling()
        with self._lock:
            new_phase = self.phase_controller.get_current_phase()
        return {
            'phase': new_phase.to_str(),
            'in_autonomous_labeling': new_phase == SoloPhase.AUTONOMOUS_LABELING,
            'finished': new_phase != SoloPhase.AUTONOMOUS_LABELING,
        }

    def should_trigger_periodic_review(self) -> bool:
        """Check if periodic review should be triggered."""
        with self._lock:
            interval = self.config.thresholds.periodic_review_interval
            return len(self.llm_labeled_ids) % interval == 0

    def _enter_review_phase(self, target_phase: SoloPhase, reason: str) -> bool:
        """Transition into a review phase, stepping through ACTIVE_ANNOTATION
        first if we're still in PARALLEL_ANNOTATION (the phase graph only allows
        PERIODIC_REVIEW / RULE_REVIEW from ACTIVE_ANNOTATION). Never lets a
        phase-graph error bubble up to the annotate route. Returns True on
        success."""
        phase = self.phase_controller.get_current_phase()
        try:
            if phase == SoloPhase.PARALLEL_ANNOTATION:
                if not self.phase_controller.transition_to(
                    SoloPhase.ACTIVE_ANNOTATION,
                    reason="Begin active annotation",
                ):
                    return False
            return self.phase_controller.transition_to(target_phase, reason=reason)
        except ValueError as e:
            logger.warning(f"Could not enter {target_phase.to_str()}: {e}")
            return False

    def check_and_enter_periodic_review(self) -> bool:
        """If a periodic review is due and there are low-confidence LLM labels to
        review, enter PERIODIC_REVIEW. Returns True if the phase changed (the
        caller should then redirect to the review page).

        Only fires from the annotation phases; the review page resets the counter
        and returns to ACTIVE_ANNOTATION when done.
        """
        phase = self.phase_controller.get_current_phase()
        if phase not in (SoloPhase.PARALLEL_ANNOTATION, SoloPhase.ACTIVE_ANNOTATION):
            return False
        if not self.validation_tracker.should_trigger_periodic_review():
            return False
        if not self.get_instances_for_review():
            # Due, but nothing low-confidence to review right now — skip this
            # cycle so the counter doesn't stay stuck above the interval.
            self.validation_tracker.reset_periodic_review_counter()
            return False
        entered = self._enter_review_phase(
            SoloPhase.PERIODIC_REVIEW, "Periodic review due"
        )
        if entered:
            logger.info("[Phase] Entering PERIODIC_REVIEW")
        return entered

    def check_and_enter_rule_review(self) -> bool:
        """If edge-case rules have been clustered into pending categories, enter
        RULE_REVIEW so the human can approve/reject them. Returns True if the
        phase changed (the caller should redirect to the rule-review page)."""
        phase = self.phase_controller.get_current_phase()
        if phase not in (SoloPhase.PARALLEL_ANNOTATION, SoloPhase.ACTIVE_ANNOTATION):
            return False
        if not self.config.edge_case_rules.enabled:
            return False
        try:
            pending = self.edge_case_rule_manager.get_pending_categories()
        except Exception:
            return False
        if not pending:
            return False
        entered = self._enter_review_phase(
            SoloPhase.RULE_REVIEW, "Edge-case rules ready for review"
        )
        if entered:
            logger.info(
                "[Phase] Entering RULE_REVIEW (%d pending categories)",
                len(pending),
            )
        return entered

    # === Background Labeling ===

    def start_background_labeling(self) -> bool:
        """
        Start background LLM labeling thread.

        Returns:
            True if started, False if already running
        """
        with self._lock:
            if self._labeling_thread is not None and self._labeling_thread.is_alive():
                logger.warning("Background labeling already running")
                return False

            # Refuse up front rather than halfway: a run stopped by the cap
            # leaves a part-labelled corpus and a bill for it. Without a cap
            # there is nothing to check, and the estimate reads every text.
            if (self._spend_cap() is not None
                    and not self._spend_allows(self.estimate_remaining_labeling_cost())):
                return False

            self._stop_labeling.clear()
            self._pause_labeling.clear()
            self._labeling_thread = threading.Thread(
                target=self._background_labeling_loop,
                name="SoloModeLabelingThread",
                daemon=True
            )
            self._labeling_thread.start()
            logger.info("Started background LLM labeling")
            return True

    # === AI spend (ai_budget.cap_usd) ===

    def _spend_cap(self) -> Optional[float]:
        from potato.ai.cost import cap_for
        return cap_for(self.app_config)

    def _spend_model(self):
        """The model a labeling call goes to first: tier 0, or the primary."""
        routing = self.config.confidence_routing
        if routing.enabled and routing.tiers:
            return routing.tiers[0].model
        if self.config.jury.enabled and self.config.jury.models:
            return self.config.jury.models[0]
        return self.config.labeling_models[0] if self.config.labeling_models else None

    def _current_prompt_chars(self) -> int:
        prompt = self.get_current_prompt()
        return len(prompt.prompt_text) if prompt else 0

    def estimate_remaining_labeling_cost(self, texts: Optional[List[str]] = None,
                                         model_config=None):
        """CostEstimate for the items the LLM has still to label, or None."""
        from . import spend
        model_config = model_config or self._spend_model()
        if model_config is None:
            return None
        if texts is None:
            texts = [inst['text'] for inst in self._get_instances_for_labeling(
                self._get_total_instance_count() or 0)]
        calls = None  # spend.estimate picks the per-item count for the model
        if self.config.jury.enabled and self.config.jury.models:
            # Every juror may be asked. Priced at the first juror's rate; an
            # early stop makes the real figure lower.
            calls = spend.calls_per_item(self.config) * len(self.config.jury.models)
        return spend.estimate(texts, model_config, self._current_prompt_chars(),
                              self.config, self.app_config, calls=calls)

    def _spend_allows(self, projected) -> bool:
        """Check ``projected`` against the cap; remember and log a refusal."""
        from potato.ai.cost import SpendCapExceeded
        from . import spend
        if projected is None:
            return True
        try:
            spend.check(self.app_config, projected)
        except SpendCapExceeded as e:
            self._spend_refusal = str(e)
            logger.error("[Spend] Background labeling refused: %s", e)
            return False
        self._spend_refusal = None
        return True

    def get_spend_refusal(self) -> Optional[str]:
        """Why background labeling last refused to run, or None."""
        return self._spend_refusal

    def get_spend_summary(self) -> Dict[str, Any]:
        """Spent so far, the cap, the estimate for what is left, any refusal.

        The estimate reads the text of every unlabelled item, and the
        dashboard asks on every refresh, so it is reused until the number of
        LLM-labelled items or the prompt version changes.
        """
        from . import spend
        key = (len(self.llm_labeled_ids), self.current_prompt_version)
        cached = getattr(self, '_remaining_estimate_cache', None)
        if cached is None or cached[0] != key:
            cached = (key, self.estimate_remaining_labeling_cost())
            self._remaining_estimate_cache = cached
        return spend.summary(self.app_config, remaining=cached[1],
                             refusal=self._spend_refusal)

    def _record_batch_spend(self, instances, routing_results=None) -> None:
        """Charge the project for one batch's LLM calls.

        With confidence routing each tier an item reached was called, so each
        tier is charged for its own attempts at its own price. A tier whose
        endpoint could not be built made no call and is not charged.
        """
        from . import spend
        if not instances:
            return
        texts = [inst['text'] for inst in instances]
        prompt_chars = self._current_prompt_chars()
        try:
            if routing_results is None:
                model_config = self._spend_model()
                if model_config is not None:
                    projected = spend.estimate(texts, model_config, prompt_chars,
                                               self.config, self.app_config)
                    spend.record(self.app_config, projected, len(instances))
                return
            attempts_per_tier: Dict[int, int] = {}
            for result in routing_results:
                for attempt in result.attempts:
                    if attempt.get('error') == 'Failed to create endpoint':
                        continue
                    i = attempt.get('tier_index', 0)
                    attempts_per_tier[i] = attempts_per_tier.get(i, 0) + 1
            tiers = self.config.confidence_routing.tiers
            for i, n in attempts_per_tier.items():
                if i < len(tiers):
                    projected = spend.estimate(texts, tiers[i].model, prompt_chars,
                                               self.config, self.app_config)
                    spend.record(self.app_config, projected, n)
        except Exception:
            logger.exception("[Spend] Could not record batch spend")

    # === Prompt evaluation: gold set and trials (evaluation.py) ===

    def _primary_schema(self) -> Dict[str, Any]:
        schemes = self.app_config.get('annotation_schemes', [])
        return schemes[0] if schemes else {}

    def _label_items_with_prompt(self, items, prompt_text: str, job,
                                 action_check: bool = True) -> Dict[str, Any]:
        """Label ``items`` ({instance_id, text}) with ``prompt_text``.

        Goes through the labeling thread's endpoint and response cache, and
        through the spend cap like background labeling. Returns
        instance_id -> LabelingResult.
        """
        schema_name = self._primary_schema().get('name', 'default')
        instances = [{'instance_id': i['instance_id'], 'text': i['text'],
                      'schema_name': schema_name} for i in items]
        if action_check and self._spend_cap() is not None:
            model = self._spend_model()
            if model is not None:
                from . import spend
                projected = spend.estimate([i['text'] for i in instances], model,
                                           len(prompt_text), self.config, self.app_config)
                if not self._spend_allows(projected):
                    raise RuntimeError(self._spend_refusal)
        results, attempted = {}, []
        try:
            for inst in instances:
                attempted.append(inst)
                results[inst['instance_id']] = self.llm_labeling_thread._label_instance(
                    inst['instance_id'], inst['text'], schema_name,
                    prompt_override=prompt_text)
                job.done += 1
        finally:
            self._record_batch_spend(attempted)
        return results

    def _prompt_text_for(self, prompt_version: Optional[int]) -> tuple:
        if prompt_version is None:
            prompt_version = self.current_prompt_version
        pv = self.get_prompt_version(prompt_version)
        if pv is None:
            raise ValueError(f"No prompt version {prompt_version}")
        return prompt_version, pv.prompt_text

    def gold_items(self):
        """The configured gold set as GoldItems, or [] when there is none."""
        from .evaluation import load_gold
        gold = self.config.gold
        if not gold.file:
            return []
        return load_gold(gold.file, self.app_config.get('task_dir', '.'),
                         gold.id_key, gold.label_key, gold.text_key)

    def start_gold_evaluation(self, prompt_version: Optional[int] = None):
        """Score a prompt version against the gold set in the background."""
        from .evaluation import score
        version, prompt_text = self._prompt_text_for(prompt_version)
        gold = self.gold_items()
        if not gold:
            raise ValueError("No gold set: set solo_mode.gold.file")
        items = [{'instance_id': g.instance_id,
                  'text': g.text if g.text is not None
                  else self._get_instance_text(g.instance_id)} for g in gold]
        missing = [i['instance_id'] for i in items if not i['text']]
        items = [i for i in items if i['text']]
        atype = self._primary_schema().get('annotation_type', 'radio')

        def work(job):
            results = self._label_items_with_prompt(items, prompt_text, job)
            predictions = {iid: (r.label if r is not None and not r.error else None)
                           for iid, r in results.items()}
            report = score(predictions, {g.instance_id: g.label for g in gold
                                         if g.instance_id not in missing}, atype)
            report.update({
                'prompt_version': version,
                'model': getattr(self._spend_model(), 'model', ''),
                'missing_text': missing[:50], 'n_missing_text': len(missing),
                'finished_at': datetime.now().isoformat(),
            })
            with self._lock:
                self._gold_results[version] = report
            self._save_state()
            return report

        return self._jobs.start('gold', len(items), work)

    def start_prompt_trial(self, n: int = 10, prompt_text: Optional[str] = None):
        """Label ``n`` unlabelled items with a prompt and return what came back."""
        import random
        if prompt_text is None:
            _, prompt_text = self._prompt_text_for(None)
        n = max(1, min(int(n), 50))
        try:
            from potato.item_state_management import get_item_state_manager
            ids = list(get_item_state_manager().instance_id_ordering)
        except Exception:
            ids = []
        pool = [i for i in ids if i not in self.human_labeled_ids] or ids
        chosen = random.Random(len(pool)).sample(pool, min(n, len(pool)))
        items = [{'instance_id': i, 'text': self._get_instance_text(i)} for i in chosen]
        items = [i for i in items if i['text']]

        def work(job):
            results = self._label_items_with_prompt(items, prompt_text, job)
            rows, labels = [], Counter()
            for item in items:
                r = results.get(item['instance_id'])
                ok = r is not None and not r.error
                if ok:
                    labels[str(r.label)] += 1
                rows.append({
                    'instance_id': item['instance_id'],
                    'text': item['text'][:300],
                    'label': r.label if ok else None,
                    'confidence': r.confidence if ok else None,
                    'reasoning': (r.reasoning or '')[:300] if ok else '',
                    'error': None if ok else (r.error if r is not None else 'no result'),
                })
            confs = [row['confidence'] for row in rows if row['confidence'] is not None]
            remaining = self.estimate_remaining_labeling_cost()
            return {
                'rows': rows,
                'label_distribution': dict(labels),
                'n_errors': sum(1 for row in rows if row['error']),
                'mean_confidence': sum(confs) / len(confs) if confs else None,
                'full_run_estimate': remaining.summary() if remaining else None,
            }

        return self._jobs.start('trial', len(items), work)

    def start_sensitivity_check(self, n_variants: int = 4, n_items: int = 20):
        """How much the labels move when the prompt is reworded.

        A revision model writes ``n_variants`` paraphrases of the current
        prompt that keep its labels and criteria; the labeling model labels
        the same items under each (Baumann et al. 2025, "Large Language Model
        Hacking"). Items come from the gold set when there is one, else from
        what the human has labelled, else from anywhere in the corpus.
        """
        import random
        from .prompt_sensitivity import generate_paraphrases, run_sensitivity

        version, base_prompt = self._prompt_text_for(None)
        n_variants = max(1, min(int(n_variants), 8))
        n_items = max(2, min(int(n_items), 100))
        ids = [g.instance_id for g in self.gold_items()] or sorted(self.human_labeled_ids)
        if not ids:
            try:
                from potato.item_state_management import get_item_state_manager
                ids = list(get_item_state_manager().instance_id_ordering)
            except Exception:
                ids = []
        chosen = random.Random(len(ids)).sample(ids, min(n_items, len(ids)))
        items = [(i, self._get_instance_text(i)) for i in chosen]
        items = [(i, t) for i, t in items if t]
        reviser = self.prompt_manager._get_revision_endpoint()
        if reviser is None:
            raise ValueError("No revision model to write paraphrases")
        schema = self._primary_schema()
        schema_name = schema.get('name', 'default')
        label_names = self.llm_labeling_thread._get_valid_labels(schema)

        def work(job):
            def generate(request_text):
                reply = reviser.query(request_text)
                return reply if isinstance(reply, str) else json.dumps(reply)

            variants = generate_paraphrases(base_prompt, n_variants, generate,
                                            preserve_terms=label_names)
            job.total = (len(variants) + 1) * len(items)
            if self._spend_cap() is not None and self._spend_model() is not None:
                from . import spend
                projected = spend.estimate(
                    [t for _, t in items] * (len(variants) + 1), self._spend_model(),
                    len(base_prompt), self.config, self.app_config)
                if not self._spend_allows(projected):
                    raise RuntimeError(self._spend_refusal)

            attempted = []

            def label(prompt, instance_id, text):
                attempted.append({'instance_id': instance_id, 'text': text})
                result = self.llm_labeling_thread._label_instance(
                    instance_id, text, schema_name, prompt_override=prompt)
                job.done += 1
                return None if result is None or result.error else result.label

            try:
                report = run_sensitivity(base_prompt, variants, items, label)
            finally:
                self._record_batch_spend(attempted)
            out = report.to_dict()
            out['prompt_version'] = version
            out['variants'] = variants
            return out

        return self._jobs.start('sensitivity', (n_variants + 1) * len(items), work)

    def get_latest_job(self, kind: str) -> Optional[Dict[str, Any]]:
        """The most recent job of ``kind`` (gold, trial, sensitivity), or None."""
        job = self._jobs.latest(kind)
        return job.to_dict() if job is not None else None

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        job = self._jobs.get(job_id)
        return job.to_dict() if job is not None else None

    def get_gold_status(self) -> Dict[str, Any]:
        """Whether a gold set is configured, and each prompt version's score."""
        latest = self._jobs.latest('gold')
        try:
            n_items = len(self.gold_items())
            load_error = None
        except Exception as e:
            n_items, load_error = 0, str(e)
        with self._lock:
            by_version = {str(v): r for v, r in sorted(self._gold_results.items())}
        return {
            'configured': bool(self.config.gold.file),
            'n_items': n_items,
            'load_error': load_error,
            'results_by_version': by_version,
            'current_prompt_version': self.current_prompt_version,
            'latest_job': latest.to_dict() if latest is not None else None,
        }

    def stop_background_labeling(self) -> None:
        """Stop background LLM labeling thread."""
        if self._labeling_thread is None:
            return

        self._stop_labeling.set()
        self._labeling_thread.join(timeout=5.0)
        self._labeling_thread = None
        logger.info("Stopped background LLM labeling")

    # === Debug: full reset ===

    def full_reset(self) -> Dict[str, Any]:
        """Debug-only: wipe the codebook and all Solo Mode tracking state,
        then restart the workflow at the SETUP phase.

        Intended for local testing, so a task/project can be re-run from
        scratch without hand-editing or deleting state files between runs.
        Does not touch the underlying annotation output storage (item
        state / user state) — only the codebook and Solo Mode's own
        bookkeeping (prompts, predictions, edge cases, ICL library, etc.).

        Stops background labeling first (outside the lock, since the
        labeling thread also acquires ``self._lock`` and a join under
        lock could stall on it).
        """
        self.stop_background_labeling()

        with self._lock:
            # Model calls already in flight (a background item whose join
            # timed out, an on-demand prefetch) finish after this and would
            # write their stale answers into the fresh state. Bumping the
            # generation makes them drop their results instead.
            self._labeling_generation += 1

            # --- Wipe the codebook, then reseed it from the config file ---
            #
            # Deletes every code in a single bulk statement rather than
            # looping codebook_service.delete_code() per code. The service
            # call fires a change notification after *each* deletion, and
            # the codebook/schema_bridge listener reseeds the codebook from
            # the scheme's *current* label list whenever it sees the
            # codebook go empty. Deleting one at a time means every
            # intermediate notify narrows that label list down further, so
            # the very last code deleted gets immediately resurrected as a
            # lone surviving code instead of the codebook ending up empty.
            # Bulk store.delete_codes() skips per-code notification.
            #
            # Once empty, we reseed from the *config file on disk* rather
            # than leaving it empty: schema_bridge treats the DB as the
            # source of truth after its first seed, so by the time a task
            # is running, scheme['labels'] already mirrors the codebook —
            # not the original YAML — and would just reseed nothing (or,
            # if left stale, whatever codes existed right before the
            # wipe). Re-reading the YAML gets back the labels the task was
            # actually configured with, matching what a brand-new task_dir
            # would start with.
            codes_deleted = 0
            try:
                import yaml as _yaml
                from potato.codebook import store as codebook_store
                from potato.codebook.schema_bridge import apply_codebook_to_schemes

                task_dir, project = self._codebook_ids()
                all_ids = [
                    c['id']
                    for c in codebook_store.list_codes(task_dir, project)
                ]
                codes_deleted = codebook_store.delete_codes(task_dir, all_ids)

                # Wipe the revision counter and every stamped
                # annotation-provenance row too — otherwise reseeding
                # below bumps the revision off of wherever it was before
                # the reset, which is now ahead of every existing stamp,
                # and the Codebook tray's review worklist instantly flags
                # every previously-labeled instance as stale even though
                # the codebook (and often the annotation itself) was just
                # wiped and rebuilt from scratch.
                from potato.codebook import clear_provenance
                clear_provenance(task_dir, project)

                config_path = (
                    self.app_config.get('__config_file__')
                    or self.app_config.get('config_file')
                )
                original_labels_by_name: Dict[str, Any] = {}
                if config_path and os.path.exists(config_path):
                    with open(config_path, 'r') as f:
                        file_config = _yaml.safe_load(f) or {}
                    for s in file_config.get('annotation_schemes', []) or []:
                        if isinstance(s, dict) and s.get('name'):
                            original_labels_by_name[s['name']] = s.get('labels', [])

                for scheme in (self.app_config.get('annotation_schemes') or []):
                    if isinstance(scheme, dict) and scheme.get('codebook'):
                        scheme['labels'] = original_labels_by_name.get(
                            scheme.get('name'), []
                        )

                # Reseeds the now-empty codebook from scheme['labels'] (just
                # restored above) and re-syncs scheme['labels']/['codebook_prompt']
                # from the freshly seeded codebook — the same chokepoint used
                # at server startup.
                apply_codebook_to_schemes(self.app_config)
            except Exception as e:
                logger.warning(f"full_reset: codebook wipe failed: {e}")

            # --- Reset tracking state to __init__ defaults ---
            self.prompt_versions = []
            self.current_prompt_version = 0
            self.task_description = ""
            self.predictions = {}
            self.human_labeled_ids = set()
            self.human_label_values = {}
            self._uncompared_human_labels = {}
            self._labeled_by_user = {}
            self.llm_labeled_ids = set()
            self.disagreement_ids = set()
            self.validation_sample_ids = set()
            self.validated_instance_ids = set()
            self.pending_relabel_ids = set()
            self.relabel_wave_size = 0
            self.edge_case_ids = set()
            self.edge_case_labels = {}
            self.confidence_history = {}
            self.agreement_metrics = AgreementMetrics()
            self._reannotation_counts = {}
            self._per_version_agreement = {}
            self._refinement_consecutive_failures = 0
            self._pending_refinements = []
            self._refinement_log = []
            self._icl_library = None
            self._last_review_revision = None
            self._codebook_changes_since_relabel = 0
            self._codebook_part_pending_changes = {}
            self._codebook_part_relabel_log = []
            self.codebook_version_history = {}
            self.pending_codebook_relabel_ids = set()
            self.codebook_relabel_wave_size = 0

            # Drop lazy-initialized components so they rebuild fresh from
            # the (now-empty) state on next access.
            self._edge_case_synthesizer = None
            self._edge_case_rule_manager = None
            self._contrast_set_generator = None
            self._prompt_manager = None
            self._instance_selector = None
            self._validation_tracker = None
            self._llm_labeling_thread = None
            self._prompt_optimizer = None
            self._confidence_router = None
            self._confusion_analyzer = None
            self._refinement_loop = None
            self._labeling_function_manager = None
            self._disagreement_explorer = None

            # --- Reset phase back to SETUP ---
            self.phase_controller.reset()

            self._save_state()

        logger.warning(
            f"Solo Mode full_reset: wiped {codes_deleted} codebook "
            "code(s) and all tracking state; phase reset to SETUP"
        )
        return {'codes_deleted': codes_deleted}

    def pause_background_labeling(self) -> bool:
        """Pause the background labeling loop without tearing down the thread.

        Returns True if the loop was running and is now paused, False if
        nothing was running.
        """
        if not self.is_background_labeling_running():
            return False
        self._pause_labeling.set()
        logger.info("Paused background LLM labeling")
        return True

    def resume_background_labeling(self) -> bool:
        """Resume a paused background labeling loop.

        Returns True if a paused loop was resumed, False if nothing was paused.
        """
        if not self.is_background_labeling_running():
            return False
        was_paused = self._pause_labeling.is_set()
        self._pause_labeling.clear()
        if was_paused:
            logger.info("Resumed background LLM labeling")
        return was_paused

    def is_background_labeling_paused(self) -> bool:
        return self._pause_labeling.is_set()

    def is_background_labeling_running(self) -> bool:
        """Check if background labeling is running (paused counts as running)."""
        return (
            self._labeling_thread is not None and
            self._labeling_thread.is_alive()
        )

    def _background_labeling_loop(self) -> None:
        """Main loop for background labeling."""
        import time

        batch_size = self.config.batches.llm_labeling_batch
        max_labels = self.config.batches.max_parallel_labels

        total_instances = self._get_total_instance_count()
        logger.info(
            f"[LLM Background] Labeling started "
            f"(batch={batch_size}, max={max_labels}, "
            f"total_instances={total_instances}, "
            f"already_labeled={len(self.llm_labeled_ids)})"
        )

        while not self._stop_labeling.is_set():
            try:
                # Honor pause requests: sleep in short polls so resume is responsive.
                if self._pause_labeling.is_set():
                    self._stop_labeling.wait(2)
                    continue

                # Check if we've hit the max parallel labels. The cap keeps
                # the LLM from running ahead of the human; once the LLM has
                # taken over there is no human to stay level with, and the
                # cap stalled autonomous labelling short of the dataset.
                autonomous = (self.phase_controller.get_current_phase()
                              == SoloPhase.AUTONOMOUS_LABELING)
                with self._lock:
                    current_count = len(self.llm_labeled_ids - self.human_labeled_ids)
                    if not autonomous and current_count >= max_labels:
                        logger.debug(f"Max parallel labels reached ({current_count})")
                        time.sleep(10)
                        continue

                # Label a batch of instances
                labeled_count = self._label_batch(batch_size)

                if labeled_count == 0:
                    # No more instances to label. In autonomous labeling that
                    # means the LLM has finished the dataset: hand off to final
                    # validation (or straight to COMPLETED when nothing is
                    # LLM-only) and stop the thread, which has nothing left.
                    self._maybe_advance_autonomous_to_validation()
                    if (autonomous and self.phase_controller.get_current_phase()
                            != SoloPhase.AUTONOMOUS_LABELING):
                        return
                    time.sleep(30)
                else:
                    logger.info(f"Labeled {labeled_count} instances in background")
                    self._save_state()

            except Exception as e:
                logger.error(f"Error in background labeling: {e}")
                time.sleep(10)

            # Wait before next batch
            self._stop_labeling.wait(5)

    def _maybe_advance_autonomous_to_validation(self) -> None:
        """Advance AUTONOMOUS_LABELING -> FINAL_VALIDATION once the LLM has
        labeled everything it can.

        Nothing else in the workflow performs this transition, so without it a
        run that reaches autonomous labeling can never reach final validation or
        COMPLETED. Called from the background loop when a labeling pass finds no
        remaining work.
        """
        with self._lock:
            if self.phase_controller.get_current_phase() != SoloPhase.AUTONOMOUS_LABELING:
                return
            # Only advance when the whole dataset is accounted for.
            total = self._get_total_instance_count()
            covered = len(self.llm_labeled_ids | self.human_labeled_ids)
            if total > 0 and covered < total:
                return
        self._finish_autonomous_labeling()

    def _label_batch(self, batch_size: int) -> int:
        """Label a batch of instances. Returns number labeled.

        Tries labeling functions first (cheap, no API calls), then
        falls through to LLM labeling for remaining instances.
        """
        generation = self._labeling_generation
        instances = self._get_instances_for_labeling(batch_size)
        if not instances:
            return 0

        labeled = 0

        # Try labeling functions first (no API cost)
        remaining = instances
        if self.config.labeling_functions.enabled:
            lf_results, remaining = self.labeling_function_manager.apply_batch(
                instances
            )
            schema_of = {inst['instance_id']: inst.get('schema_name')
                         for inst in instances}
            schemas = self.app_config.get('annotation_schemes', [])
            default_schema = (
                schemas[0].get('name', 'default') if schemas else 'default'
            )
            for result in lf_results:
                # Record as LLM prediction with labeling_function source, under
                # the schema the instance was queued for.
                schema_name = schema_of.get(result.instance_id) or default_schema
                prediction = LLMPrediction(
                    instance_id=result.instance_id,
                    schema_name=schema_name,
                    predicted_label=result.label,
                    confidence_score=result.vote_agreement,
                    uncertainty_score=1.0 - result.vote_agreement,
                    prompt_version=self.current_prompt_version,
                    model_name='labeling_function',
                    reasoning=f"Labeled by {len(result.votes)} labeling functions",
                )
                self.set_llm_prediction(
                    result.instance_id, schema_name, prediction
                )
                # Same as an LLM label: compare against a human label the
                # item already has, or the agreement metrics never see it.
                self._retroactive_compare(result.instance_id, schema_name)
                labeled += 1

        if not remaining:
            return labeled

        # The cap is checked per batch as well as at start: the start-up
        # estimate assumed no labeling-function hits and one tier per item.
        if self._spend_cap() is not None and not self._spend_allows(
                self.estimate_remaining_labeling_cost(
                    texts=[inst['text'] for inst in remaining])):
            self.pause_background_labeling()
            return labeled

        if self.config.jury.enabled:
            return labeled + self._label_with_jury(remaining)

        # Label remaining with LLM
        router = self.confidence_router
        attempted = []
        routing_results = [] if router is not None else None
        try:
            if router is not None:
                for inst in remaining:
                    attempted.append(inst)
                    result = router.route_instance(
                        inst['instance_id'], inst['text'], inst['schema_name']
                    )
                    routing_results.append(result)
                    if generation != self._labeling_generation:
                        break       # reset mid-batch: drop, don't write stale
                    tier_confidences = [a['confidence'] for a in result.attempts
                                        if 'confidence' in a]
                    if tier_confidences:
                        self._routing_min_confidence[inst['instance_id']] = min(
                            tier_confidences)
                    if result.accepted and result.labeling_result:
                        self._handle_labeling_result(result.labeling_result)
                        labeled += 1
                    elif result.labeling_result and result.labeling_result.error:
                        self._labeling_error_count += 1
                        self._last_labeling_error = result.labeling_result.error
            else:
                for inst in remaining:
                    # Let the item the human is looking at go first, then
                    # skip anything that got labeled on demand meanwhile.
                    self._wait_for_on_demand_idle()
                    if self.get_llm_prediction(
                            inst['instance_id'], inst['schema_name']) is not None:
                        continue
                    attempted.append(inst)
                    result = self.llm_labeling_thread._label_instance(
                        inst['instance_id'], inst['text'], inst['schema_name']
                    )
                    if generation != self._labeling_generation:
                        break       # reset mid-batch: drop, don't write stale
                    if result and not result.error:
                        self._handle_labeling_result(result)
                        labeled += 1
                    elif result and result.error:
                        self._labeling_error_count += 1
                        self._last_labeling_error = result.error
        finally:
            # A batch that dies partway still paid for every call before it.
            self._record_batch_spend(attempted, routing_results)
        return labeled

    def _jury_endpoints(self) -> List[Any]:
        """One endpoint per jury model, built once. A model whose endpoint
        cannot be built is left out and logged."""
        if getattr(self, '_jury_endpoint_cache', None) is None:
            from .llm_labeler import LLMLabelingThread
            built = []
            for model_config in self.config.jury.models:
                try:
                    ep = LLMLabelingThread.create_endpoint_from_model_config(model_config)
                except Exception as e:
                    logger.error("[Jury] Could not build %s: %s", model_config.model, e)
                    ep = None
                if ep is not None:
                    built.append((model_config, ep))
            self._jury_endpoint_cache = built
        return self._jury_endpoint_cache

    def _label_with_jury(self, instances: List[Dict[str, Any]]) -> int:
        """Label ``instances`` by jury vote (jury.py). Returns the number labelled."""
        from . import spend
        from .jury import run_jury
        from .llm_labeler import LabelingResult

        jurors = self._jury_endpoints()
        if len(jurors) < 2:
            self._labeling_error_count += 1
            self._last_labeling_error = (
                f"Jury needs two working models; {len(jurors)} could be built")
            return 0
        atype = self.get_annotation_type()
        labeled = 0
        calls_per_juror = Counter()
        texts = {}
        try:
            for inst in instances:
                texts[inst['instance_id']] = inst['text']
                verdict = run_jury(
                    [ep for _, ep in jurors],
                    lambda ep: self.llm_labeling_thread._label_instance(
                        inst['instance_id'], inst['text'], inst['schema_name'],
                        endpoint=ep),
                    atype, early_stop=self.config.jury.early_stop)
                calls_per_juror.update(verdict['calls'].keys())
                if verdict['label'] is None:
                    self._labeling_error_count += 1
                    self._last_labeling_error = 'No juror returned a valid label'
                    continue
                vote_text = '; '.join(
                    f"{v['model']}: {v['label']}" for v in verdict['votes'])
                self._handle_labeling_result(LabelingResult(
                    instance_id=inst['instance_id'],
                    schema_name=inst['schema_name'],
                    label=verdict['label'],
                    confidence=verdict['confidence'],
                    uncertainty=1.0 - verdict['confidence'],
                    reasoning=f"Jury of {len(verdict['votes'])}: {vote_text}",
                    prompt_version=self.current_prompt_version,
                    model_name='jury:' + ','.join(m.model for m, _ in jurors),
                ))
                labeled += 1
        finally:
            prompt_chars = self._current_prompt_chars()
            for i, n in calls_per_juror.items():
                model_config = jurors[i][0]
                try:
                    projected = spend.estimate(
                        list(texts.values()), model_config, prompt_chars,
                        self.config, self.app_config)
                    spend.record(self.app_config, projected, n)
                except Exception:
                    logger.exception("[Spend] Could not record jury spend")
        return labeled

    def _get_instances_for_labeling(self, batch_size: int) -> List[Dict[str, Any]]:
        """Get unlabeled instances for background labeling.

        Returns:
            List of dicts with instance_id, text, and schema_name.
        """
        try:
            from potato.item_state_management import get_item_state_manager
            ism = get_item_state_manager()
        except Exception:
            return []

        schemes = self.app_config.get('annotation_schemes', [])
        schema_name = schemes[0].get('name', 'default') if schemes else 'default'

        # Collect candidate IDs under the lock, then fetch texts outside it
        # to avoid blocking the main thread during potentially slow text lookups.
        # Note: we do NOT filter out human_labeled_ids — the LLM should label
        # instances the human has already annotated so retroactive comparison
        # can update agreement metrics. Only skip instances the LLM already labeled.
        with self._lock:
            candidate_ids = [
                instance_id for instance_id in ism.instance_id_ordering
                if instance_id not in self.llm_labeled_ids
            ]

        instances = []
        for instance_id in candidate_ids:
            text = self._get_instance_text(instance_id)
            if text:
                instances.append({
                    'instance_id': instance_id,
                    'text': text,
                    'schema_name': schema_name,
                })
            if len(instances) >= batch_size:
                break
        return instances

    # === Validation ===

    def select_validation_sample(self, sample_size: int) -> List[str]:
        """
        Select a random sample of LLM-labeled instances for validation.

        Args:
            sample_size: Number of instances to select

        Returns:
            List of instance IDs for validation
        """
        import random

        with self._lock:
            # Get instances labeled only by LLM (not by human)
            llm_only = self.llm_labeled_ids - self.human_labeled_ids
            llm_only = llm_only - self.validation_sample_ids  # Exclude already validated

            available = list(llm_only)
            sample_size = min(sample_size, len(available))

            sample = random.sample(available, sample_size)
            self.validation_sample_ids.update(sample)

            logger.info(f"Selected {len(sample)} instances for validation")
            return sample

    # === State Persistence ===

    def _save_state(self) -> None:
        """Save manager state to disk.

        Thread-safe: acquires self._lock (RLock) so callers that already
        hold the lock won't deadlock, while callers from background threads
        (e.g., labeling loop, rule clustering) are properly serialized.
        """
        if not self.config.state_dir:
            return

        with self._lock:
            try:
                os.makedirs(self.config.state_dir, exist_ok=True)
                filepath = os.path.join(self.config.state_dir, self._state_file)

                state = {
                    'task_description': self.task_description,
                    'current_prompt_version': self.current_prompt_version,
                    'prompt_versions': [p.to_dict() for p in self.prompt_versions],
                    'predictions': {
                        iid: {s: p.to_dict() for s, p in schemas.items()}
                        for iid, schemas in self.predictions.items()
                    },
                    'human_labeled_ids': list(self.human_labeled_ids),
                    'human_label_values': self.human_label_values,
                    'uncompared_human_labels': self._uncompared_human_labels,
                    'labeled_by_user': {
                        u: list(ids) for u, ids in self._labeled_by_user.items()
                    },
                    'llm_labeled_ids': list(self.llm_labeled_ids),
                    'disagreement_ids': list(self.disagreement_ids),
                    'reviewed_disagreements': sorted(self._reviewed_disagreements),
                    'validation_sample_ids': list(self.validation_sample_ids),
                    'validated_instance_ids': list(self.validated_instance_ids),
                    'pending_relabel_ids': list(self.pending_relabel_ids),
                    'relabel_wave_size': self.relabel_wave_size,
                    'pending_codebook_relabel_ids': list(
                        self.pending_codebook_relabel_ids),
                    'codebook_relabel_wave_size': self.codebook_relabel_wave_size,
                    'codebook_changes_since_relabel':
                        self._codebook_changes_since_relabel,
                    'codebook_part_pending_changes':
                        self._codebook_part_pending_changes,
                    'codebook_part_relabel_log': self._codebook_part_relabel_log,
                    'codebook_version_history': self.codebook_version_history,
                    'needs_final_override_choice':
                        self.needs_final_override_choice,
                    'edge_case_ids': list(self.edge_case_ids),
                    'edge_case_labels': self.edge_case_labels,
                    'agreement_metrics': self.agreement_metrics.to_dict(),
                    'confidence_history': {
                        iid: entries
                        for iid, entries in self.confidence_history.items()
                    },
                    'reannotation_counts': self._reannotation_counts,
                    'per_version_agreement': self._per_version_agreement,
                    'anchoring': self.anchoring.to_dict(),
                    'routing_min_confidence': self._routing_min_confidence,
                    'gold_results': {str(k): v for k, v in self._gold_results.items()},
                    'refinement_consecutive_failures': self._refinement_consecutive_failures,
                    'pending_refinements': self._pending_refinements,
                    'refinement_log': self._refinement_log[-50:],  # Keep last 50
                    'icl_library': self._icl_library.to_dict() if self._icl_library else None,
                    # Codebook re-review bookmark: the changelog revision the
                    # listener/sweep has already processed. Persisted so a
                    # restart resumes from here instead of re-flooding the
                    # review queue from revision 0. None means "no change
                    # observed yet" (baseline is set lazily on first edit).
                    'last_review_revision': self._last_review_revision,
                }

                # Include edge case rule manager state inline
                if self._edge_case_rule_manager is not None:
                    state['edge_case_rule_data'] = self._edge_case_rule_manager.to_dict()

                # Persist synthesized/labeled edge cases and reviewed
                # contrast pairs so a restart mid-calibration doesn't lose
                # the human labels the contrast-set step depends on.
                if self._edge_case_synthesizer is not None:
                    state['edge_case_synthesis_data'] = self._edge_case_synthesizer.to_dict()
                if self._contrast_set_generator is not None:
                    state['contrast_set_data'] = self._contrast_set_generator.to_dict()

                # Persist ValidationTracker so confusion matrix and comparison
                # history survive restarts. Without this, /api/confusion-analysis,
                # /api/disagreement-explorer, and the dashboard's confusion tab
                # all reset to empty on every server restart.
                if self._validation_tracker is not None:
                    state['validation_tracker'] = self._validation_tracker.to_dict()

                # Include confidence routing stats (informational only)
                if self._confidence_router is not None:
                    state['confidence_routing_stats'] = self._confidence_router.get_stats()

                # Atomic write
                temp_path = filepath + '.tmp'
                with open(temp_path, 'w') as f:
                    json.dump(state, f, indent=2)
                os.replace(temp_path, filepath)

            except Exception as e:
                logger.error(f"Error saving Solo Mode state: {e}")

    def load_state(self) -> bool:
        """
        Load manager state from disk.

        Returns:
            True if state was loaded
        """
        if not self.config.state_dir:
            return False

        filepath = os.path.join(self.config.state_dir, self._state_file)

        if not os.path.exists(filepath):
            return False

        try:
            with open(filepath, 'r') as f:
                state = json.load(f)

            with self._lock:
                self.task_description = state.get('task_description', '')
                self.current_prompt_version = state.get('current_prompt_version', 0)

                self.prompt_versions = [
                    PromptVersion.from_dict(p)
                    for p in state.get('prompt_versions', [])
                ]

                self.predictions = {
                    iid: {
                        s: LLMPrediction.from_dict(p)
                        for s, p in schemas.items()
                    }
                    for iid, schemas in state.get('predictions', {}).items()
                }

                self.human_labeled_ids = set(state.get('human_labeled_ids', []))
                self.human_label_values = state.get('human_label_values', {})
                self._uncompared_human_labels = state.get(
                    'uncompared_human_labels', {})
                self._labeled_by_user = {
                    u: set(ids)
                    for u, ids in state.get('labeled_by_user', {}).items()
                }
                self.llm_labeled_ids = set(state.get('llm_labeled_ids', []))
                self.disagreement_ids = set(state.get('disagreement_ids', []))
                self._reviewed_disagreements = set(state.get('reviewed_disagreements', []))
                self.validation_sample_ids = set(state.get('validation_sample_ids', []))
                self.validated_instance_ids = set(state.get('validated_instance_ids', []))
                self.pending_relabel_ids = set(state.get('pending_relabel_ids', []))
                self.relabel_wave_size = state.get('relabel_wave_size', 0)
                # Deliberately NOT restoring a "running" flag for the
                # codebook relabel sweep — a restart kills the thread, so
                # any instances still pending just wait for the next
                # codebook edit to retrigger a fresh sweep rather than
                # claiming to be mid-run forever.
                self.pending_codebook_relabel_ids = set(
                    state.get('pending_codebook_relabel_ids', []))
                self.codebook_relabel_wave_size = state.get(
                    'codebook_relabel_wave_size', 0)
                self._codebook_changes_since_relabel = state.get(
                    'codebook_changes_since_relabel', 0)
                self._codebook_part_pending_changes = dict(
                    state.get('codebook_part_pending_changes', {}))
                self._codebook_part_relabel_log = state.get(
                    'codebook_part_relabel_log', [])
                self.codebook_version_history = {
                    int(k): v for k, v in
                    state.get('codebook_version_history', {}).items()
                }
                self.needs_final_override_choice = state.get(
                    'needs_final_override_choice', False)
                self.edge_case_ids = set(state.get('edge_case_ids', []))
                self.edge_case_labels = state.get('edge_case_labels', {})

                # Restore cartography confidence history
                raw_history = state.get('confidence_history', {})
                self.confidence_history = {
                    iid: [(entry[0], entry[1]) for entry in entries]
                    for iid, entries in raw_history.items()
                }

                metrics = state.get('agreement_metrics', {})
                self.agreement_metrics = AgreementMetrics(
                    total_compared=metrics.get('total_compared', 0),
                    agreements=metrics.get('agreements', 0),
                    disagreements=metrics.get('disagreements', 0),
                    agreement_rate=metrics.get('agreement_rate', 0.0),
                    stale=metrics.get('stale', False),
                    pending_codebook_changes=metrics.get(
                        'pending_codebook_changes', 0),
                    stale_parts=dict(metrics.get('stale_parts', {})),
                )

                # Restore reannotation counts
                self._reannotation_counts = state.get('reannotation_counts', {})

                # Restore the codebook re-review bookmark so the listener
                # resumes from the last processed changelog revision rather
                # than re-reviewing (and re-flagging) earlier changes. Absent
                # key -> None (treated as "no baseline yet").
                self._last_review_revision = state.get('last_review_revision')

                # Restore per-version agreement tracking
                raw_pva = state.get('per_version_agreement', {})
                self._per_version_agreement = {
                    int(k): v for k, v in raw_pva.items()
                }
                self.anchoring.load(state.get('anchoring'))
                self._routing_min_confidence = dict(
                    state.get('routing_min_confidence') or {})
                self._gold_results = {
                    int(k): v for k, v in (state.get('gold_results') or {}).items()}

                # Restore validated refinement state
                self._refinement_consecutive_failures = state.get(
                    'refinement_consecutive_failures', 0
                )
                self._pending_refinements = state.get('pending_refinements', [])
                self._refinement_log = state.get('refinement_log', [])
                icl_data = state.get('icl_library')
                if icl_data:
                    from .refinement.icl_library import ICLLibrary
                    self._icl_library = ICLLibrary.from_dict(icl_data)

                # Load edge case rule manager state
                ecr_data = state.get('edge_case_rule_data')
                if ecr_data:
                    from .edge_case_rules import EdgeCaseRuleManager
                    self._edge_case_rule_manager = EdgeCaseRuleManager.from_dict(
                        ecr_data, state_dir=self.config.state_dir
                    )

                # Restore ValidationTracker (confusion matrix + comparison history)
                vt_data = state.get('validation_tracker')
                if vt_data:
                    self.validation_tracker.from_dict(vt_data)

                # Restore synthesized/labeled edge cases and reviewed
                # contrast pairs
                ecs_data = state.get('edge_case_synthesis_data')
                if ecs_data:
                    self.edge_case_synthesizer.from_dict(ecs_data)
                cs_data = state.get('contrast_set_data')
                if cs_data:
                    self.contrast_set_generator.from_dict(cs_data)

            # Load phase state
            self.phase_controller.load_state()

            logger.info("Loaded Solo Mode state")

            # Auto-start background labeling in every phase whose entry
            # starts it (see advance_to_phase), plus AUTONOMOUS_LABELING: the
            # move on to FINAL_VALIDATION happens inside the loop, so a restart
            # there without the loop left the run stalled.
            current_phase = self.phase_controller.get_current_phase()
            if current_phase in _LABELING_PHASES:
                self.start_background_labeling()

            return True

        except Exception as e:
            logger.error(f"Error loading Solo Mode state: {e}")
            return False

    # === Route Helper Methods ===
    # These methods provide simplified interfaces for the routes

    def get_current_prompt_text(self) -> str:
        """Get current prompt text as string (for routes)."""
        prompt = self.get_current_prompt()
        return prompt.prompt_text if prompt else ""

    def get_llm_prediction_for_instance(self, instance_id: str) -> Optional[Dict[str, Any]]:
        """Get LLM prediction as dict for an instance (for routes)."""
        with self._lock:
            if instance_id not in self.predictions:
                return None
            # Return first schema's prediction
            for schema_name, pred in self.predictions[instance_id].items():
                return {
                    'label': pred.predicted_label,
                    'confidence': pred.confidence_score,
                    'reasoning': pred.reasoning,
                    'schema': schema_name,
                }
            return None

    def get_prompt_preview(self, instance_id: str) -> Optional[Dict[str, Any]]:
        """The exact prompt the LLM would see for ``instance_id``, broken
        into its component sections, plus the codebook revision currently
        in effect.

        Powers the "Prompt the LLM sees" panel on the annotate screen: it
        runs the same ``_build_full_prompt`` the labeling thread uses (no
        model call), so editing the codebook and refreshing shows the
        ``## Codebook`` block change live, and the revision badge advances.
        """
        text = self._get_instance_text(instance_id)
        if not text:
            return None

        schemes = self.app_config.get('annotation_schemes', [])
        schema_info = schemes[0] if schemes else {}
        schema_name = schema_info.get('name', 'default')

        try:
            thread = self.llm_labeling_thread
            labels = thread._extract_labels(schema_info)
            assembled = dict(thread._build_full_prompt(
                text, labels, schema_info))
        except Exception as e:
            logger.warning(
                f"Prompt preview failed for {instance_id}: {e}")
            return None

        revision = None
        try:
            from potato.codebook import current_revision
            task_dir = self.app_config.get('task_dir', '.')
            project = self.app_config.get('annotation_task_name') or 'default'
            revision = current_revision(task_dir, project)
        except Exception:
            pass

        assembled['instance_id'] = instance_id
        assembled['schema_name'] = schema_name
        assembled['codebook_revision'] = revision
        assembled['prompt_version'] = self.current_prompt_version
        return assembled

    def get_or_create_llm_suggestion(
        self, instance_id: str
    ) -> Optional[Dict[str, Any]]:
        """Return the LLM's suggestion for ``instance_id``, labeling it on
        the spot if the background thread hasn't reached it yet.

        The annotate screen calls this so the human always sees the model's
        take on the instance in front of them — making the "LLM labels
        alongside you" behaviour visible instead of dependent on background
        timing or the current phase. Best-effort: returns None when no model
        is configured or the call fails.
        """
        existing = self.get_llm_prediction_for_instance(instance_id)
        if existing is not None:
            return existing

        # One on-demand call per instance at a time: the annotate page's
        # prefetch and the compare-on-submit call usually overlap. The
        # second caller waits for the first's answer instead of labeling
        # the item again (a duplicate used to replace the compared
        # prediction). While any on-demand call runs, the background batch
        # yields (see _wait_for_on_demand_idle) so the item in front of the
        # human isn't stuck behind a batch of ten.
        with self._on_demand_lock:
            done = self._on_demand_inflight.get(instance_id)
            owner = done is None
            if owner:
                done = threading.Event()
                self._on_demand_inflight[instance_id] = done
                self._on_demand_active += 1
                self._on_demand_idle.clear()
        if not owner:
            done.wait(timeout=300)
            return self.get_llm_prediction_for_instance(instance_id)

        try:
            generation = self._labeling_generation
            text = self._get_instance_text(instance_id)
            if not text:
                return None

            schemes = self.app_config.get('annotation_schemes', [])
            schema_info = schemes[0] if schemes else {}
            schema_name = schema_info.get('name', 'default')

            try:
                result = self.llm_labeling_thread._label_instance(
                    instance_id, text, schema_name)
            except Exception as e:
                logger.warning(
                    f"On-demand LLM suggestion failed for {instance_id}: {e}")
                return None

            if (result is None or getattr(result, 'error', None)
                    or result.label is None):
                return None
            if generation != self._labeling_generation:
                logger.info(f"Dropping on-demand label for {instance_id}: "
                            "state was reset while the model was answering")
                return None

            self.set_llm_prediction(instance_id, schema_name, LLMPrediction(
                instance_id=instance_id,
                schema_name=schema_name,
                predicted_label=result.label,
                confidence_score=result.confidence,
                uncertainty_score=result.uncertainty,
                prompt_version=result.prompt_version or self.current_prompt_version,
                model_name=result.model_name,
                reasoning=result.reasoning,
            ))
            return self.get_llm_prediction_for_instance(instance_id)
        finally:
            with self._on_demand_lock:
                self._on_demand_inflight.pop(instance_id, None)
                self._on_demand_active -= 1
                if self._on_demand_active <= 0:
                    self._on_demand_active = 0
                    self._on_demand_idle.set()
            done.set()

    def _wait_for_on_demand_idle(self, timeout: float = 120.0) -> None:
        """Called by the background batch before each item: give way to any
        on-demand call (the item the human is looking at) first."""
        self._on_demand_idle.wait(timeout=timeout)

    def get_annotation_stats(self, user_id: Optional[str] = None) -> Dict[str, Any]:
        """Get annotation statistics for the status display.

        ``human_labeled`` stays the task-wide total (everyone combined) —
        used on the dashboard. Pass ``user_id`` to also get ``my_labeled``,
        that one user's own count, for screens that show "You labeled: N"
        (the annotate screen). Without it, ``my_labeled`` is omitted.
        """
        with self._lock:
            total = self._get_total_instance_count()
            stats = {
                'human_labeled': len(self.human_labeled_ids),
                'llm_labeled': len(self.llm_labeled_ids),
                'remaining': total - len(self.human_labeled_ids | self.llm_labeled_ids),
                'total': total,
                'agreement_rate': self.agreement_metrics.agreement_rate,
                'agreement_stale': self.agreement_metrics.stale,
                'pending_codebook_changes':
                    self.agreement_metrics.pending_codebook_changes,
                'stale_parts': dict(self.agreement_metrics.stale_parts),
            }
            if user_id is not None:
                stats['my_labeled'] = len(self._labeled_by_user.get(user_id, ()))
            return stats

    def _get_total_instance_count(self) -> int:
        """Get total number of instances."""
        try:
            from potato.item_state_management import get_item_state_manager
            ism = get_item_state_manager()
            return len(ism.instance_id_ordering)
        except Exception:
            return 0

    def get_annotation_type(self) -> str:
        """Annotation type of the (single) scheme solo mode operates on."""
        schemes = self.app_config.get('annotation_schemes', [])
        return schemes[0].get('annotation_type', 'radio') if schemes else 'radio'

    def get_available_labels(self) -> List[str]:
        """Get available labels from the (first) annotation scheme.

        Solo mode keys off schemes[0] everywhere (labeling, recording, agreement,
        prediction). Flattening labels from every scheme let the annotate UI show
        options that are never actually recorded/predicted, so a pick from a
        second scheme was stored as a first-scheme annotation. Return only the
        first scheme's labels so the UI matches what is processed.
        """
        labels = []
        schemes = self.app_config.get('annotation_schemes', [])
        if not schemes:
            return labels
        scheme = schemes[0]
        raw_labels = scheme.get('labels', [])
        if raw_labels:
            for label in raw_labels:
                if isinstance(label, str):
                    labels.append(label)
                elif isinstance(label, dict):
                    labels.append(label.get('name', str(label)))
        elif scheme.get('annotation_type') == 'likert' and scheme.get('size'):
            # Likert scales are defined by size + min_label/max_label, not an
            # explicit label list. Derive numeric scale points (1..size) so the
            # annotate UI renders buttons and the likert_tolerance agreement
            # check gets int-parseable values.
            labels = [str(i) for i in range(1, int(scheme['size']) + 1)]
        return labels

    def check_for_disagreement(self, instance_id: str, human_label: Any) -> bool:
        """Check if there's a disagreement between human and LLM."""
        with self._lock:
            if instance_id not in self.predictions:
                return False
            for schema_name, pred in self.predictions[instance_id].items():
                if pred.agrees_with_human is False and not pred.disagreement_resolved:
                    return True
            return False

    def get_disagreement(self, instance_id: str) -> Optional[Dict[str, Any]]:
        """Get disagreement details for an instance."""
        with self._lock:
            if instance_id not in self.predictions:
                return None
            for schema_name, pred in self.predictions[instance_id].items():
                if pred.agrees_with_human is False and not pred.disagreement_resolved:
                    return {
                        'id': f"{instance_id}:{schema_name}",
                        'instance_id': instance_id,
                        'schema_name': schema_name,
                        'text': self._get_instance_text(instance_id),
                        'human_label': pred.human_label,
                        'llm_label': pred.predicted_label,
                        'llm_reasoning': pred.reasoning,
                        'pending_count': len(self.get_pending_disagreements()),
                    }
            return None

    def _get_instance_text(self, instance_id: str) -> str:
        """Get text for an instance."""
        try:
            from potato.item_state_management import get_item_state_manager
            ism = get_item_state_manager()
            item = ism.get_item(instance_id)
            if item:
                return item.get_displayed_text()
        except Exception:
            pass
        return ""

    def record_human_annotation(
        self,
        instance_id: str,
        annotation: Any,
        user_id: str,
        suggestion_visible: Optional[bool] = None,
        accepted_suggestion: bool = False,
    ) -> None:
        """Record a human annotation (simplified interface for routes)."""
        # Get first schema name
        schemes = self.app_config.get('annotation_schemes', [])
        schema_name = schemes[0].get('name', 'default') if schemes else 'default'
        self.record_human_label(
            instance_id, schema_name, annotation, user_id,
            suggestion_visible=suggestion_visible,
            accepted_suggestion=accepted_suggestion)

        # Check if refinement loop should trigger
        self._maybe_trigger_refinement()

    def get_human_label_for_instance(self, instance_id: str) -> Optional[Any]:
        """The human's previously-submitted label for ``instance_id``, if
        any. Used when Back/Next navigation (or the codebook worklist's
        "Go" button) lands on an instance the annotator already labeled, so
        the annotate screen can pre-select it instead of looking blank."""
        if instance_id not in self.human_labeled_ids:
            return None
        schemes = self.app_config.get('annotation_schemes', [])
        schema_name = schemes[0].get('name', 'default') if schemes else 'default'
        prediction = self.get_llm_prediction(instance_id, schema_name)
        if prediction is not None and prediction.human_label is not None:
            # A resolved disagreement's final label is the resolution (e.g. the
            # human accepted the model's label), not the first answer, which
            # stays on human_label only so blind agreement keeps measuring
            # the independent judgment.
            if (prediction.disagreement_resolved
                    and prediction.resolution_label is not None):
                return prediction.resolution_label
            return prediction.human_label
        # No prediction yet (or it was replaced): fall back to the stored value.
        return self.human_label_values.get(instance_id, {}).get(schema_name)

    def get_llm_labeling_stats(self) -> Dict[str, Any]:
        """Get LLM labeling statistics."""
        with self._lock:
            total = self._get_total_instance_count()
            # Instances the LLM still has to label = total minus those it has
            # already labeled (a meaningful "queue", not a hardcoded 0).
            queue_size = max(0, total - len(self.llm_labeled_ids))
            stats = {
                'labeled_count': len(self.llm_labeled_ids),
                'queue_size': queue_size,
                'error_count': self._labeling_error_count,
                'last_error': self._last_labeling_error,
                'is_paused': self.is_background_labeling_paused(),
                'is_running': (
                    self.is_background_labeling_running()
                    and not self.is_background_labeling_paused()
                ),
            }
            stats['confidence_routing'] = (
                # The property builds the router when routing is configured, so
                # a restart with nothing left to label still reports it.
                self.confidence_router.get_stats()
                if self.confidence_router is not None
                else {'enabled': False}
            )
            cache = (self._llm_labeling_thread.label_cache
                     if self._llm_labeling_thread is not None else None)
            stats['cache'] = cache.stats() if cache is not None else {
                'enabled': self.config.cache.enabled}
            return stats

    def get_validation_progress(self) -> Dict[str, Any]:
        """Get validation progress."""
        with self._lock:
            total = len(self.validation_sample_ids)
            # Count validated — specifically instances that went through
            # record_validation (the /solo/validation screen), not just
            # "has any human label from anywhere". human_labeled_ids gets
            # written by several unrelated flows (regular annotate,
            # disagreement resolution, and revisiting an instance via the
            # Codebook tray's stale-review worklist) — using it here meant
            # relabeling something for a totally different reason could
            # silently satisfy final validation for that instance without
            # the user ever seeing the validation screen.
            completed_ids = self.validation_sample_ids & self.validated_instance_ids
            validated = len(completed_ids)

            # record_validation() -> record_human_label() already sets
            # agrees_with_human per prediction when the validator's label
            # is recorded — this just reads that back instead of the
            # hardcoded 0.0/0 that used to sit here (the sidebar's
            # "Accuracy" stat has been silently showing 0% regardless of
            # actual performance).
            schemes = self.app_config.get('annotation_schemes', [])
            schema_name = schemes[0].get('name', 'default') if schemes else 'default'
            agreements = 0
            compared = 0
            for instance_id in completed_ids:
                prediction = self.predictions.get(instance_id, {}).get(schema_name)
                if prediction is None or prediction.agrees_with_human is None:
                    continue
                compared += 1
                if prediction.agrees_with_human:
                    agreements += 1

            return {
                'total_samples': total,
                'validated': validated,
                'remaining': total - validated,
                'percent_complete': (validated / total * 100) if total > 0 else 0,
                'validation_accuracy': (agreements / compared) if compared > 0 else 0.0,
                'agreements': agreements,
                'compared': compared,
            }

    def get_validation_comparison(self, instance_id: str) -> Optional[Dict[str, Any]]:
        """The LLM-vs-human comparison for one already-validated instance,
        for the post-submit reveal on the validation screen — this is
        deliberately not exposed until after the human has already given
        their own independent label (see get_validation_samples(), which
        never carries the LLM's label into the pre-submission page)."""
        schemes = self.app_config.get('annotation_schemes', [])
        schema_name = schemes[0].get('name', 'default') if schemes else 'default'
        with self._lock:
            prediction = self.predictions.get(instance_id, {}).get(schema_name)
            if prediction is None or prediction.human_label is None:
                return None
            return {
                'llm_label': prediction.predicted_label,
                'human_label': prediction.human_label,
                'agreed': bool(prediction.agrees_with_human),
            }

    def get_validation_samples(self) -> List[Dict[str, Any]]:
        """Get validation samples still awaiting a human judgment.

        Deliberately excludes the LLM's label/confidence: this is meant
        to be an independent, blind judgment, not "does this look right"
        — the LLM's answer is only surfaced afterward, via
        get_validation_comparison(), once the human's own label is
        already locked in."""
        with self._lock:
            samples = []
            for instance_id in self.validation_sample_ids:
                if instance_id not in self.validated_instance_ids:
                    pred = self.get_llm_prediction_for_instance(instance_id)
                    if pred:
                        samples.append({
                            'instance_id': instance_id,
                            'text': self._get_instance_text(instance_id),
                        })
            return samples

    def record_validation(
        self,
        instance_id: str,
        human_label: Any,
        notes: str = ""
    ) -> None:
        """Record a validation result."""
        # Get first schema name
        schemes = self.app_config.get('annotation_schemes', [])
        schema_name = schemes[0].get('name', 'default') if schemes else 'default'
        self.record_human_label(instance_id, schema_name, human_label, 'validator')
        self.validated_instance_ids.add(instance_id)
        if notes:
            try:
                from potato.solo_mode import annotation_notes
                task_dir, project = self._codebook_ids()
                annotation_notes.save_note(
                    task_dir, project=project, instance_id=instance_id,
                    schema_name=schema_name, note=notes, source='validation',
                    label=str(human_label) if human_label is not None else None)
                self._maybe_auto_suggest_from_notes()
            except Exception:
                logger.debug("could not persist validation note",
                             exc_info=True)

    def approve_llm_label(self, instance_id: str) -> None:
        """Approve an LLM label during review."""
        # Mark as validated/approved
        with self._lock:
            self.human_labeled_ids.add(instance_id)

    def correct_llm_label(self, instance_id: str, corrected_label: Any) -> None:
        """Correct an LLM label during review."""
        schemes = self.app_config.get('annotation_schemes', [])
        schema_name = schemes[0].get('name', 'default') if schemes else 'default'
        self.record_human_label(instance_id, schema_name, corrected_label, 'reviewer')

    def get_instances_for_review(self) -> List[Dict[str, Any]]:
        """Get low-confidence instances for periodic review."""
        with self._lock:
            instances = []
            low_conf_preds = self.get_low_confidence_predictions()
            for pred in low_conf_preds[:10]:  # Limit to 10
                if pred.instance_id not in self.human_labeled_ids:
                    instances.append({
                        'id': pred.instance_id,
                        'text': self._get_instance_text(pred.instance_id),
                        'llm_label': pred.predicted_label,
                        'reasoning': pred.reasoning,
                        'confidence': pred.confidence_score,
                    })
            return instances

    def get_all_annotations(self) -> Dict[str, Any]:
        """Get all annotations for export."""
        with self._lock:
            return {
                'human_labels': list(self.human_labeled_ids),
                'llm_labels': {
                    iid: {s: p.to_dict() for s, p in schemas.items()}
                    for iid, schemas in self.predictions.items()
                },
            }

    def get_process_export_zip(self) -> bytes:
        """Organized process data as a ZIP: behavioral metadata, the
        validation sample split into separate human/LLM files, and the
        cooperative (main-annotation) agreed/resolved records. Kept
        separate from get_final_dataset_csv() — see process_export.py."""
        from .process_export import build_zip
        with self._lock:
            return build_zip(self)

    def get_final_dataset_csv(self) -> str:
        """A lean, readable per-instance export: final label + where it
        came from (you, the LLM, agreed, or resolved after disagreement).
        Deliberately excludes calibration data and raw behavioral logs —
        see final_dataset.py for why."""
        from .final_dataset import build_rows, to_csv
        with self._lock:
            rows = build_rows(self)
        return to_csv(rows)

    def get_next_instance_data(self, user_id: str) -> Optional[Dict[str, Any]]:
        """Get full instance data for the next instance to annotate."""
        instance_id = self.get_next_instance_for_human(user_id)
        if not instance_id:
            return None
        return {
            'id': instance_id,
            'text': self._get_instance_text(instance_id),
        }

    # === Status ===

    def get_status(self) -> Dict[str, Any]:
        """Get comprehensive status information."""
        with self._lock:
            current_prompt = self.get_current_prompt()

            return {
                'enabled': self.config.enabled,
                'phase': self.phase_controller.get_status(),
                'prompt': {
                    'current_version': self.current_prompt_version,
                    'total_versions': len(self.prompt_versions),
                    'current_prompt_length': (
                        len(current_prompt.prompt_text) if current_prompt else 0
                    ),
                },
                'labeling': {
                    'human_labeled': len(self.human_labeled_ids),
                    'llm_labeled': len(self.llm_labeled_ids),
                    'overlap': len(self.human_labeled_ids & self.llm_labeled_ids),
                    'llm_only': len(self.llm_labeled_ids - self.human_labeled_ids),
                    'background_running': self.is_background_labeling_running(),
                },
                'agreement': self.agreement_metrics.to_dict(),
                'agreement_by_prompt_version': {
                    str(v): {
                        'compared': d['compared'],
                        'agreements': d['agreements'],
                        'rate': d['agreements'] / d['compared'] if d['compared'] > 0 else 0,
                    }
                    for v, d in self._per_version_agreement.items()
                },
                'disagreements': {
                    'total': len(self.disagreement_ids),
                    'pending': len(self.get_pending_disagreements()),
                },
                'validation': {
                    'sample_size': len(self.validation_sample_ids),
                },
                'edge_cases': {
                    'count': len(self.edge_case_ids),
                },
                'curriculum': self.get_curriculum_status(),
                'anchoring': self.get_anchoring_stats(),
                'edge_case_rules': (
                    self.edge_case_rule_manager.get_stats()
                    if self._edge_case_rule_manager is not None
                    else {'total_rules': 0, 'total_categories': 0}
                ),
                'confidence_routing': (
                    self.confidence_router.get_stats()
                    if self.confidence_router is not None
                    else {'enabled': False}
                ),
                'thresholds': {
                    'end_human_annotation_agreement': self.config.thresholds.end_human_annotation_agreement,
                    'minimum_validation_sample': self.config.thresholds.minimum_validation_sample,
                    'should_end_human_annotation': self.should_end_human_annotation(),
                },
            }

    def shutdown(self) -> None:
        """Shutdown the manager, stopping background threads."""
        self.stop_background_labeling()
        self._save_state()
        logger.info("SoloModeManager shutdown complete")


# === Singleton Management ===

def init_solo_mode_manager(config_data: Dict[str, Any]) -> Optional[SoloModeManager]:
    """
    Initialize the singleton SoloModeManager.

    Args:
        config_data: Full application configuration

    Returns:
        SoloModeManager instance, or None if disabled
    """
    global _SOLO_MODE_MANAGER

    with _SOLO_MODE_LOCK:
        if _SOLO_MODE_MANAGER is None:
            solo_config = parse_solo_mode_config(config_data)

            if not solo_config.enabled:
                logger.info("Solo Mode disabled in config")
                return None

            # Validate config
            errors = solo_config.validate(config_data.get('annotation_schemes'))
            if errors:
                for error in errors:
                    logger.error(f"Solo Mode config error: {error}")
                return None

            _SOLO_MODE_MANAGER = SoloModeManager(solo_config, config_data)
            _SOLO_MODE_MANAGER.load_state()

    return _SOLO_MODE_MANAGER


def get_solo_mode_manager() -> Optional[SoloModeManager]:
    """Get the singleton SoloModeManager instance."""
    return _SOLO_MODE_MANAGER


def clear_solo_mode_manager() -> None:
    """Clear the singleton (for testing)."""
    global _SOLO_MODE_MANAGER

    with _SOLO_MODE_LOCK:
        if _SOLO_MODE_MANAGER is not None:
            _SOLO_MODE_MANAGER.shutdown()
        _SOLO_MODE_MANAGER = None
