"""
Adjudication Module

An adjudication system where designated users
review items with multiple annotations, resolve disagreements, and produce
gold-standard final decisions.

Adjudication is NOT a phase — it's a parallel workflow accessible via a dedicated
/adjudicate route, available to users with adjudicator privileges. This avoids
disrupting the existing phase progression system.

Key Components:
- AdjudicationConfig: Configuration dataclass for adjudication settings
- AdjudicationItem: Represents an item eligible for adjudication with all annotations
- AdjudicationDecision: Represents an adjudicator's final decision on an item
- AdjudicationManager: Singleton manager for the adjudication workflow

The workflow:
1. Annotators complete annotations via /annotate (existing workflow)
2. AdjudicationManager monitors annotation counts and agreement
3. Items are flagged when criteria are met (min annotations, low agreement)
4. Adjudicators review items via /adjudicate and submit decisions
5. Final dataset CLI merges unanimous + adjudicated decisions
"""

import hashlib
import json
import logging
import math
import os
import threading
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Any, Set, Tuple

from potato.server_utils import annotation_values

logger = logging.getLogger(__name__)

# Singleton instance
_ADJUDICATION_MANAGER = None
_ADJUDICATION_LOCK = threading.Lock()


@dataclass
class AdjudicationConfig:
    """Configuration for adjudication features."""
    enabled: bool = False
    adjudicator_users: List[str] = field(default_factory=list)

    # Trigger criteria
    min_annotations: int = 2
    require_fully_annotated: bool = False
    agreement_threshold: float = 0.75
    show_all_items: bool = False

    # Display options
    show_annotator_names: bool = True
    show_timing_data: bool = True
    show_agreement_scores: bool = True
    fast_decision_warning_ms: int = 2000

    # Adjudicator metadata fields
    require_confidence: bool = True
    require_notes_on_override: bool = False
    error_taxonomy: List[str] = field(default_factory=lambda: [
        "ambiguous_text", "guideline_gap", "annotator_error",
        "edge_case", "subjective_disagreement", "other"
    ])

    # Similarity (Phase 3, optional)
    similarity_enabled: bool = False
    similarity_model: str = "all-MiniLM-L6-v2"
    similarity_top_k: int = 5
    similarity_precompute: bool = True

    # Machine raters. Off by default, so an existing study's queue is unchanged.
    # On, declared tools and models enter the queue as participants and a human
    # adjudicator resolves what they disagreed about -- which is the whole shape
    # of the problem when N annotation pipelines disagree and no gold standard
    # exists. See potato/annotator_origin.py.
    include_machine_annotators: bool = False
    # Floor on how many *people* an item needs before it can be adjudicated.
    # Zero is meaningful and deliberate: four tools and no humans is a valid
    # queue, because the adjudicator is the human in that design.
    min_human_annotations: int = 0
    # How agreement settles an item: "unanimous" (every annotator) or
    # "majority" (more than half, on one-answer schemes).
    consensus: str = "unanimous"
    # Share of agreed items queued anyway, as an audit of the agreement.
    audit_unanimous_rate: float = 0.0
    audit_seed: int = 0

    # Output
    output_subdir: str = "adjudication"


def _marked_schemes(user_state, instance_id: str) -> set:
    """Schemes with a span, link or event from this annotator on the item."""
    out = set()
    stores = (getattr(user_state, "instance_id_to_span_to_value", None) or {},
              getattr(user_state, "instance_id_to_link_to_value", None) or {},
              getattr(user_state, "instance_id_to_event_to_value", None) or {})
    for store in stores:
        entries = store.get(instance_id) or {}
        for key, value in entries.items():
            for obj in (key, value):
                schema = (obj.get("schema") if isinstance(obj, dict)
                          else getattr(obj, "schema", None)
                          or (obj.get_schema() if callable(getattr(obj, "get_schema", None))
                              else None))
                if schema:
                    out.add(str(schema))
                    break
    return out


#: How a "Nothing to mark here" answer reads where a label would be shown.
NOTHING_HERE_LABEL = "Nothing to mark here"
#: A consensus vote for spans, which have no label to show.
_SPANS_VOTE = object()

#: A "Nothing to mark here" answer, when answers are compared as JSON text.
#: Not valid JSON, so no stored value can collide with it.
_NOTHING_VALUE = "<nothing_here>"


def _nothing_schemes(user_state, instance_id: str) -> List[str]:
    """The schemes this annotator answered "Nothing to mark here" on, sorted."""
    get = getattr(user_state, "get_nothing_schemas", None)
    return sorted(get(instance_id)) if callable(get) else []


def _nothing_as_empty(item_annotations: Dict[str, Dict],
                      item_nothing: Optional[Dict[str, List[str]]],
                      schema: str) -> List[list]:
    """One empty answer per annotator who said "Nothing to mark here".

    For the schemes whose answer is a list of shapes or segments: two
    annotators who both said it agree, and one who said it against one who
    drew does not. Marks stored beside a tick are the answer, so a tick
    counts only where the annotator stored nothing for the scheme.
    """
    return [[] for user_id, schemes in (item_nothing or {}).items()
            if schema in schemes
            and schema not in (item_annotations.get(user_id) or {})]


def _has_marks(item_annotations: Dict[str, Dict], item_spans: Dict[str, List[Dict]],
               user_id: str, schema: str, scheme_def: Optional[dict]) -> bool:
    """Whether this annotator stored marks (not an empty structure) for a scheme."""
    if any(isinstance(sp, dict) and sp.get("schema") == schema
           for sp in (item_spans.get(user_id) or [])):
        return True
    value = (item_annotations.get(user_id) or {}).get(schema)
    if value is None:
        return False
    atype = (scheme_def or {}).get("annotation_type", "")
    if isinstance(value, dict):
        return any(annotation_values.value_has_answer(v, atype, str(k))
                   for k, v in value.items())
    return annotation_values.value_has_answer(value, atype, "_data")


def _nothing_agreement(item_annotations: Dict[str, Dict],
                       item_spans: Dict[str, List[Dict]],
                       item_nothing: Dict[str, List[str]], schema: str,
                       scheme_def: Optional[dict]) -> Optional[float]:
    """Pairwise agreement on whether a scheme has anything to mark.

    None unless someone answered "Nothing to mark here" and at least one pair
    can be compared: a pair of ticks agrees, a tick and marks disagree, and a
    pair of marks is left out (this does not compare marks).
    """
    answers = []
    for user_id in set(item_annotations) | set(item_spans) | set(item_nothing):
        if _has_marks(item_annotations, item_spans, user_id, schema, scheme_def):
            answers.append("marks")
        elif schema in (item_nothing.get(user_id) or ()):
            answers.append("nothing")
    if "nothing" not in answers:
        return None
    pairs = [(a, b) for i, a in enumerate(answers) for b in answers[i + 1:]
             if "nothing" in (a, b)]
    if not pairs:
        return None
    return sum(1 for a, b in pairs if a == b) / len(pairs)


@dataclass
class AdjudicationItem:
    """Represents an item eligible for adjudication with all annotator data."""
    instance_id: str
    annotations: Dict[str, Dict[str, Any]]  # user_id -> {schema: {label: value}}
    span_annotations: Dict[str, List[Dict]]  # user_id -> [span_dict, ...]
    behavioral_data: Dict[str, Dict]  # user_id -> {total_time_ms, ...}
    agreement_scores: Dict[str, float]  # schema_name -> agreement score
    overall_agreement: Optional[float]  # None: no schema could be scored
    num_annotators: int
    status: str = "pending"  # pending, in_progress, completed, skipped
    assigned_adjudicator: Optional[str] = None
    mace_predictions: Dict[str, Any] = field(default_factory=dict)  # schema -> predicted label
    # user_id -> short origin label, for participants that are not people. An
    # adjudicator choosing between two answers needs to know that one of them
    # came from a tool, and which version of it.
    annotator_origins: Dict[str, str] = field(default_factory=dict)
    # user_id -> the schemes that annotator answered "Nothing to mark here"
    # (schemas/nothing_option.py). That answer is not a label or a span, so
    # without this the adjudicator saw the annotator as having left it blank.
    nothing_here: Dict[str, List[str]] = field(default_factory=dict)
    # user_id -> {schema: text}: why a rater gave its answer, where the rater
    # recorded one (a model's reasoning, an imported rationale column).
    rationales: Dict[str, Dict[str, str]] = field(default_factory=dict)
    # Queued although its annotators agreed: a random audit of agreement.
    audit: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary for JSON output."""
        result = {
            "instance_id": self.instance_id,
            "annotations": self.annotations,
            "span_annotations": self.span_annotations,
            "behavioral_data": self.behavioral_data,
            "agreement_scores": self.agreement_scores,
            "overall_agreement": self.overall_agreement,
            "num_annotators": self.num_annotators,
            "status": self.status,
            "assigned_adjudicator": self.assigned_adjudicator,
        }
        if self.mace_predictions:
            result["mace_predictions"] = self.mace_predictions
        if self.annotator_origins:
            result["annotator_origins"] = self.annotator_origins
        if self.nothing_here:
            result["nothing_here"] = self.nothing_here
        if self.rationales:
            result["rationales"] = self.rationales
        if self.audit:
            result["audit"] = True
        return result


@dataclass
class AdjudicationDecision:
    """Represents an adjudicator's final decision on an item."""
    instance_id: str
    adjudicator_id: str
    timestamp: str  # ISO format string
    label_decisions: Dict[str, Any]  # schema -> value
    span_decisions: List[Dict]  # list of span dicts
    source: Dict[str, str]  # schema -> "annotator_X" | "adjudicator" | "merged"
    confidence: str  # "high", "medium", "low"
    notes: str
    error_taxonomy: List[str]
    guideline_update_flag: bool = False
    guideline_update_notes: str = ""
    time_spent_ms: int = 0
    # What each adopted answer's author was, captured when the decision was
    # made. Stored rather than derived, because a later config edit could
    # otherwise change what a past decision appears to have meant.
    source_origins: Dict[str, str] = field(default_factory=dict)
    # Schemes the adjudicator ruled "Nothing to mark here" on
    # (schemas/nothing_option.py). Without it a ruling of "no marks" could not
    # be told apart from a scheme left undecided.
    nothing_here: List[str] = field(default_factory=list)
    # The item was an audit of agreement: its annotators had agreed, and the
    # adjudicator's answer measures whether they were right.
    audit: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary for JSON output."""
        result = {
            "instance_id": self.instance_id,
            "adjudicator_id": self.adjudicator_id,
            "timestamp": self.timestamp,
            "label_decisions": self.label_decisions,
            "span_decisions": self.span_decisions,
            "source": self.source,
            "confidence": self.confidence,
            "notes": self.notes,
            "error_taxonomy": self.error_taxonomy,
            "guideline_update_flag": self.guideline_update_flag,
            "guideline_update_notes": self.guideline_update_notes,
            "time_spent_ms": self.time_spent_ms,
            "source_origins": self.source_origins,
        }
        if self.nothing_here:
            result["nothing_here"] = list(self.nothing_here)
        if self.audit:
            result["audit"] = True
        return result

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "AdjudicationDecision":
        """Deserialize from dictionary."""
        return cls(
            instance_id=d["instance_id"],
            adjudicator_id=d["adjudicator_id"],
            timestamp=d["timestamp"],
            label_decisions=d.get("label_decisions", {}),
            span_decisions=d.get("span_decisions", []),
            source=d.get("source", {}),
            # Absent stays absent: a record saved without a confidence must
            # not reload as "medium", a value nobody chose.
            confidence=d.get("confidence") or "",
            notes=d.get("notes", ""),
            error_taxonomy=d.get("error_taxonomy", []),
            guideline_update_flag=d.get("guideline_update_flag", False),
            guideline_update_notes=d.get("guideline_update_notes", ""),
            time_spent_ms=d.get("time_spent_ms", 0),
            source_origins=d.get("source_origins", {}) or {},
            nothing_here=list(d.get("nothing_here") or []),
            audit=bool(d.get("audit", False)),
        )


class AdjudicationManager:
    """
    Manages the adjudication workflow including queue building, agreement
    computation, decision storage, and final dataset generation.

    Follows the singleton pattern used by QualityControlManager.
    """

    def __init__(self, config: Dict[str, Any]):
        """
        Initialize the adjudication manager.

        Args:
            config: The full application configuration dictionary
        """
        self.config = config
        self.logger = logging.getLogger(__name__)
        self._lock = threading.RLock()

        # Parse configuration
        self.adj_config = self._parse_config(config)

        # Queue and decisions
        self.queue: Dict[str, AdjudicationItem] = {}  # instance_id -> AdjudicationItem
        self.decisions: Dict[str, AdjudicationDecision] = {}  # instance_id -> decision
        self._queue_built = False
        self._built_at = 0.0

        # Load any previously saved decisions
        self._load_decisions()

        # Initialize similarity engine (Phase 3)
        self.similarity_engine = None
        if self.adj_config.similarity_enabled:
            from potato.similarity import init_similarity_engine
            self.similarity_engine = init_similarity_engine(config, self.adj_config)
            if (self.similarity_engine and self.similarity_engine.enabled
                    and self.adj_config.similarity_precompute):
                self._precompute_similarities()

        self.logger.info(
            f"AdjudicationManager initialized: enabled={self.adj_config.enabled}, "
            f"adjudicators={self.adj_config.adjudicator_users}"
        )

    def _parse_config(self, config: Dict[str, Any]) -> AdjudicationConfig:
        """Parse adjudication configuration from the main config."""
        adj = AdjudicationConfig()

        adj_config = config.get("adjudication", {})
        if not adj_config or not adj_config.get("enabled", False):
            return adj

        adj.enabled = True
        adj.adjudicator_users = adj_config.get("adjudicator_users", [])
        adj.min_annotations = adj_config.get("min_annotations", 2)
        adj.require_fully_annotated = adj_config.get("require_fully_annotated", False)
        adj.agreement_threshold = adj_config.get("agreement_threshold", 0.75)
        adj.show_all_items = adj_config.get("show_all_items", False)
        adj.show_annotator_names = adj_config.get("show_annotator_names", True)
        adj.show_timing_data = adj_config.get("show_timing_data", True)
        adj.show_agreement_scores = adj_config.get("show_agreement_scores", True)
        adj.fast_decision_warning_ms = adj_config.get("fast_decision_warning_ms", 2000)
        adj.require_confidence = adj_config.get("require_confidence", True)
        adj.require_notes_on_override = adj_config.get("require_notes_on_override", False)

        if "error_taxonomy" in adj_config:
            adj.error_taxonomy = adj_config["error_taxonomy"]

        # Similarity settings
        sim_config = adj_config.get("similarity", {})
        if sim_config.get("enabled", False):
            adj.similarity_enabled = True
            adj.similarity_model = sim_config.get("model", "all-MiniLM-L6-v2")
            adj.similarity_top_k = sim_config.get("top_k", 5)
            adj.similarity_precompute = sim_config.get("precompute_on_start", True)

        adj.include_machine_annotators = bool(
            adj_config.get("include_machine_annotators", False))
        adj.min_human_annotations = int(
            adj_config.get("min_human_annotations", 0))
        adj.consensus = str(adj_config.get("consensus") or "unanimous")
        adj.audit_unanimous_rate = float(
            adj_config.get("audit_unanimous_rate") or 0.0)
        adj.audit_seed = int(adj_config.get("audit_seed") or 0)

        adj.output_subdir = adj_config.get("output_subdir", "adjudication")

        return adj

    def is_adjudicator(self, username: str) -> bool:
        """Check if a user is an authorized adjudicator."""
        if not self.adj_config.enabled:
            return False
        return username in self.adj_config.adjudicator_users

    #: Passes build_queue makes when a save on another thread changes a
    #: dict it is reading ("changed size during iteration").
    _BUILD_ATTEMPTS = 3

    def build_queue(self) -> List[AdjudicationItem]:
        """
        Scan all user annotations and build the adjudication queue.

        The scan reads the annotators' state without their locks while
        saves go on, so a pass can meet a dict that changed size under it.
        The pass is made again; its writes are per item and the removal of
        items that stopped qualifying comes last, so a broken pass removes
        nothing. After the last attempt the queue built before is kept.
        """
        with self._lock:
            for attempt in range(self._BUILD_ATTEMPTS):
                try:
                    return self._build_queue_once()
                except RuntimeError as exc:
                    if "changed size during iteration" not in str(exc):
                        raise
                    self.logger.debug("Adjudication queue scan %d met a concurrent "
                                      "save; scanning again", attempt + 1)
            if not self._queue_built:
                raise RuntimeError("The adjudication queue could not be scanned "
                                   "while annotations were being saved")
            self.logger.warning("Adjudication queue scan kept meeting concurrent "
                                "saves; serving the queue from the last scan")
            self._built_at = time.monotonic()
            return list(self.queue.values())

    def _build_queue_once(self) -> List[AdjudicationItem]:
        """
        One pass of :meth:`build_queue`.

        Items become eligible when they have enough annotations and
        agreement is below the threshold.

        Returns:
            List of AdjudicationItem objects
        """
        from potato.user_state_management import get_user_state_manager
        from potato.item_state_management import get_item_state_manager

        with self._lock:
            usm = get_user_state_manager()
            ism = get_item_state_manager()

            # Get all annotation schemes from config
            annotation_schemes = self.config.get("annotation_schemes", [])
            scheme_names = [s.get("name", "") for s in annotation_schemes]

            # Items that qualify on this scan. One queued earlier that no
            # longer does (its annotators now agree, or a machine rater's
            # answers were replaced) leaves the queue below, or the
            # adjudicator is shown a dispute that is over, with the old
            # answers.
            qualified = set()

            # Iterate over all items
            for instance_id, item in ism.iter_items():
                instance_id_str = str(instance_id)

                # A decided item already queued is marked completed. One that
                # is not, because the queue lives in memory and the server
                # restarted, is rebuilt below as completed: skipping it emptied
                # the "completed" view after every restart, and an adjudicator
                # could no longer open a decision decisions.json still held.
                decided = instance_id_str in self.decisions
                if decided and instance_id_str in self.queue:
                    self.queue[instance_id_str].status = "completed"
                    continue

                # Get all annotators for this item
                annotators = ism.instance_annotators.get(instance_id, set())
                # Filter out adjudicators from annotator list
                annotators = {
                    u for u in annotators
                    if u not in self.adj_config.adjudicator_users
                }

                # Declared machine raters. Excluding adjudicators is the
                # existing precedent for dropping a class of participant, and
                # this extends it: a tool is kept out of the queue unless the
                # study says otherwise, so no existing queue changes shape.
                from potato.annotator_origin import describe, is_machine

                item_origins = {}
                humans = set()
                for u in sorted(annotators):
                    ustate = usm.get_user_state(u)
                    if ustate is not None and is_machine(ustate):
                        item_origins[u] = describe(ustate)
                    else:
                        humans.add(u)

                if not self.adj_config.include_machine_annotators:
                    annotators = humans
                    item_origins = {}

                if len(annotators) < self.adj_config.min_annotations:
                    continue

                # A floor on people, separate from the floor on participants.
                # Default 0: four tools and no humans is a valid queue, because
                # the adjudicator is the human in that design.
                if len(humans) < self.adj_config.min_human_annotations:
                    continue

                # Check if we require fully annotated items. "Fully" is the
                # item's own cap, which overlap sampling and adaptive boost
                # can set below or above the study-wide one; try_enqueue_item
                # applies the same test, so the two never disagree about an
                # item and a rebuild does not drop one it auto-routed.
                if not self._fully_annotated(ism, instance_id, annotators):
                    continue

                # Collect annotations from all annotators
                item_annotations = {}
                item_spans = {}
                item_behavioral = {}
                item_nothing = {}

                for user_id in annotators:
                    user_state = usm.get_user_state(user_id)
                    if not user_state:
                        continue

                    # Get label annotations
                    label_annots = user_state.instance_id_to_label_to_value.get(
                        instance_id_str, {}
                    )
                    if label_annots:
                        item_annotations[user_id] = self._serialize_labels(
                            label_annots, user_state, instance_id_str)

                    # Get span annotations
                    span_annots = user_state.instance_id_to_span_to_value.get(
                        instance_id_str, {}
                    )
                    if span_annots:
                        item_spans[user_id] = self._serialize_spans(span_annots)

                    # Get behavioral data
                    bd = user_state.instance_id_to_behavioral_data.get(
                        instance_id_str, {}
                    )
                    if bd:
                        item_behavioral[user_id] = self._serialize_behavioral(bd)

                    nothing = _nothing_schemes(user_state, instance_id_str)
                    if nothing:
                        item_nothing[user_id] = nothing

                if not item_annotations and not item_spans and not item_nothing:
                    continue

                # Compute agreement scores
                agreement_scores = self._compute_agreement(
                    item_annotations, scheme_names, item_nothing, item_spans
                )
                overall = self._compute_overall_agreement(agreement_scores)

                # Filter by agreement. An item with no score is queued:
                # nothing shows its annotators agreed. A decided item was
                # queued once; it stays, whatever the agreement says now. An
                # agreed item drawn for the audit is queued too.
                agreed = self._agreed(overall, item_annotations, scheme_names,
                                      item_spans, item_nothing)
                audit = agreed and self._in_audit_sample(instance_id_str)
                if (not self.adj_config.show_all_items and not decided
                        and agreed and not audit):
                    continue

                # Preserve existing status if already in queue
                existing = self.queue.get(instance_id_str)
                status = existing.status if existing else "pending"
                if decided:
                    status = "completed"
                assigned = existing.assigned_adjudicator if existing else None

                # Enrich with MACE predictions if available
                mace_preds = {}
                try:
                    from potato.mace_manager import get_mace_manager
                    mace_mgr = get_mace_manager()
                    if mace_mgr and mace_mgr.results:
                        for sname in scheme_names:
                            pred = mace_mgr.get_prediction(instance_id_str, sname)
                            if pred is not None:
                                mace_preds[sname] = pred
                except Exception:
                    pass  # MACE is optional

                self.queue[instance_id_str] = AdjudicationItem(
                    instance_id=instance_id_str,
                    annotations=item_annotations,
                    span_annotations=item_spans,
                    behavioral_data=item_behavioral,
                    agreement_scores=agreement_scores,
                    overall_agreement=overall,
                    num_annotators=len(annotators),
                    status=status,
                    assigned_adjudicator=assigned,
                    mace_predictions=mace_preds,
                    annotator_origins=item_origins,
                    nothing_here=item_nothing,
                    rationales=self._rationales(usm, instance_id_str, annotators),
                    audit=audit,
                )
                qualified.add(instance_id_str)

            # Not a decided item, and not one an adjudicator has open: those
            # stay whatever the answers say now.
            for queued_id in list(self.queue):
                entry = self.queue[queued_id]
                if (queued_id not in qualified
                        and queued_id not in self.decisions
                        and entry.status in ("pending", "skipped")
                        and not entry.assigned_adjudicator):
                    del self.queue[queued_id]

            self._queue_built = True
            self._built_at = time.monotonic()
            return list(self.queue.values())

    #: How old the queue may get before a read rescans it. Answers change
    #: after the queue is built (an annotator edits one, a machine rater's
    #: file is replaced), and the queue was built once per process, so a
    #: disagreement that arose after the first visit never reached it.
    RESCAN_SECONDS = 15.0

    def _ensure_queue(self, refresh: bool = False) -> None:
        """Build the queue, or rescan it if ``refresh`` or it is stale."""
        if (refresh or not self._queue_built
                or time.monotonic() - self._built_at >= self.RESCAN_SECONDS):
            self.build_queue()

    def _majority_labels(self, item_annotations: Dict[str, Dict[str, Any]],
                         scheme_names: List[str]
                         ) -> Optional[Tuple[Dict[str, Any], set]]:
        """The labels a majority settles, and the annotators who gave them.

        ``consensus.settle`` decides, so the queue, the final dataset and the
        ``panel_csv`` export agree on every item. Each label returned is the
        stored answer of an annotator who gave it.
        """
        from potato.consensus import answer_key, settle
        schemes = {s.get("name"): s for s in self.config.get("annotation_schemes", [])
                   if isinstance(s, dict)}
        wanted = set(scheme_names)
        votes = {u: {name: answer_key(schemes.get(name) or {}, value)
                     for name, value in a.items() if name in wanted}
                 for u, a in item_annotations.items()}
        settled = settle(votes, schemes, "majority")
        if settled is None:
            return None
        keys, voters = settled
        labels = {}
        for name, key in keys.items():
            giver = next(u for u in sorted(voters) if votes[u].get(name) == key)
            labels[name] = item_annotations[giver][name]
        return labels, voters

    def _agreed(self, overall: Optional[float], item_annotations, scheme_names,
                item_spans=None, item_nothing=None) -> bool:
        """Whether the annotators' agreement settles the item."""
        if overall is not None and overall >= self.adj_config.agreement_threshold:
            return True
        if (self.adj_config.consensus == "majority" and not item_spans
                and not item_nothing):
            return self._majority_labels(item_annotations, scheme_names) is not None
        return False

    def _in_audit_sample(self, instance_id: str) -> bool:
        """Whether an agreed item is drawn for the audit.

        A hash of the seed and the item id, not a random draw, so the sample
        is the same on every rebuild and after a restart: an item does not
        enter and leave the queue as it is rescanned.
        """
        rate = self.adj_config.audit_unanimous_rate
        if rate <= 0:
            return False
        import hashlib
        digest = hashlib.sha256(
            f"{self.adj_config.audit_seed}:{instance_id}".encode()).digest()
        return int.from_bytes(digest[:8], "big") / 2 ** 64 < rate

    def rater_accuracy(self) -> Dict[str, Any]:
        """Each rater's answers scored against the adjudicated labels.

        For every decided item and every scheme the decision settled, each
        annotator who answered it is right when their answer selects the same
        labels the decision does (``_answer_set``). Unanimous and majority
        items are left out: there the raters made the label, so scoring them
        against it would count their own agreement as accuracy.

        Audit items are reported on their own too: how often the adjudicator
        overturned an agreement, which is the error rate of the items that
        skipped adjudication.
        """
        from potato.annotator_origin import describe, is_machine
        from potato.item_state_management import get_item_state_manager
        from potato.user_state_management import get_user_state_manager

        usm, ism = get_user_state_manager(), get_item_state_manager()
        adjudicators = set(self.adj_config.adjudicator_users)

        from potato.consensus import answer_key
        schemes = {sc.get("name"): sc for sc in self.config.get("annotation_schemes", [])
                   if isinstance(sc, dict)}

        raters: Dict[str, Dict[str, Any]] = {}
        audits = {"n_items": 0, "overturned": 0, "items_overturned": []}
        with self._lock:
            decisions = list(self.decisions.values())
        for decision in decisions:
            iid = str(decision.instance_id)
            annotators = [u for u in ism.instance_annotators.get(iid, set())
                          if u not in adjudicators]
            answers = {}
            for user_id in annotators:
                state = usm.get_user_state(user_id)
                if state is None:
                    continue
                labels = state.instance_id_to_label_to_value.get(iid, {})
                if labels:
                    answers[user_id] = (state, self._serialize_labels(labels, state, iid))
            overturned = False
            for schema, value in (decision.label_decisions or {}).items():
                # One comparable form for both sides: a rater's stored
                # {"text_box": "a"} and the decision's "a" are the same answer.
                scheme = schemes.get(schema) or {}
                truth = answer_key(scheme, value)
                if not truth:
                    continue
                given_sets = []
                for user_id, (state, serialized) in answers.items():
                    if schema not in serialized:
                        continue
                    given = answer_key(scheme, serialized[schema])
                    given_sets.append(given)
                    entry = raters.setdefault(user_id, {
                        "id": user_id,
                        "kind": "machine" if is_machine(state) else "human",
                        "origin": describe(state), "schemes": {}})
                    stats = entry["schemes"].setdefault(
                        schema, {"n": 0, "correct": 0, "confusion": {}})
                    stats["n"] += 1
                    stats["correct"] += int(given == truth)
                    row = stats["confusion"].setdefault(truth, {})
                    row[given] = row.get(given, 0) + 1
                # An audited item was settled by its raters' agreement
                # (unanimous, majority or agreement_threshold), so it is
                # overturned when the ruling differs from the answer they
                # settled on, not when any one rater was outvoted. A tie at
                # the top settled nothing, so the ruling overturns it unless
                # it is one of the tied answers.
                if decision.audit and given_sets:
                    counts = Counter(given_sets)
                    top = max(counts.values())
                    if truth not in {k for k, c in counts.items() if c == top}:
                        overturned = True
            if decision.audit:
                audits["n_items"] += 1
                if overturned:
                    audits["overturned"] += 1
                    audits["items_overturned"].append(iid)

        for entry in raters.values():
            n = sum(st["n"] for st in entry["schemes"].values())
            correct = sum(st["correct"] for st in entry["schemes"].values())
            for st in entry["schemes"].values():
                st["accuracy"] = st["correct"] / st["n"] if st["n"] else None
            entry["n"] = n
            entry["accuracy"] = correct / n if n else None
        audits["overturn_rate"] = (audits["overturned"] / audits["n_items"]
                                   if audits["n_items"] else None)
        return {
            "n_decisions": len(decisions),
            "raters": sorted(raters.values(),
                             key=lambda r: (r["kind"] != "machine", r["id"])),
            "audit": audits,
        }

    def _rationales(self, usm, instance_id: str, annotators) -> Dict[str, Dict[str, str]]:
        out = {}
        for user_id in annotators:
            state = usm.get_user_state(user_id)
            notes = (getattr(state, "instance_id_to_rationale", None) or {}).get(
                instance_id) if state is not None else None
            if notes:
                out[user_id] = dict(notes)
        return out

    def _fully_annotated(self, ism, instance_id, annotators) -> bool:
        """``require_fully_annotated``: the item has reached its own cap."""
        if not self.adj_config.require_fully_annotated:
            return True
        cap_for = getattr(ism, "_get_annotator_cap_for_item", None)
        cap = cap_for(instance_id) if cap_for else ism.max_annotations_per_item
        return not (cap > 0 and len(annotators) < cap)

    def try_enqueue_item(self, instance_id: str) -> bool:
        """
        Evaluate a single item and, if it qualifies, add it to the queue.

        Called when an overlap-sample item saturates so that low-agreement
        items show up in the adjudication queue without needing a full
        ``build_queue()`` rescan. Returns True if the item ended up in the
        queue, False otherwise.
        """
        if not self.adj_config.enabled:
            return False

        from potato.user_state_management import get_user_state_manager
        from potato.item_state_management import get_item_state_manager

        usm = get_user_state_manager()
        ism = get_item_state_manager()
        if usm is None or ism is None:
            return False

        with self._lock:
            instance_id_str = str(instance_id)
            if instance_id_str in self.decisions:
                return False
            item = ism.find_item(instance_id)
            if item is None:
                return False

            annotators = {
                u for u in ism.instance_annotators.get(instance_id, set())
                if u not in self.adj_config.adjudicator_users
            }
            # The same participant filters build_queue applies. This path used
            # to skip them, so a declared tool's labels reached the queue on
            # auto-route that a rebuild would have kept out, and an item with
            # too few people was queued anyway.
            from potato.annotator_origin import describe, is_machine
            item_origins = {}
            humans = set()
            for u in sorted(annotators):
                ustate = usm.get_user_state(u)
                if ustate is not None and is_machine(ustate):
                    item_origins[u] = describe(ustate)
                else:
                    humans.add(u)
            if not self.adj_config.include_machine_annotators:
                annotators = humans
                item_origins = {}
            if len(annotators) < self.adj_config.min_annotations:
                return False
            if len(humans) < self.adj_config.min_human_annotations:
                return False
            if not self._fully_annotated(ism, instance_id, annotators):
                return False

            scheme_names = [s.get("name", "") for s in self.config.get("annotation_schemes", [])]
            item_annotations: Dict[str, Any] = {}
            item_spans: Dict[str, Any] = {}
            item_behavioral: Dict[str, Any] = {}
            item_nothing: Dict[str, List[str]] = {}
            for user_id in annotators:
                ustate = usm.get_user_state(user_id)
                if not ustate:
                    continue
                la = ustate.instance_id_to_label_to_value.get(instance_id_str, {})
                if la:
                    item_annotations[user_id] = self._serialize_labels(
                        la, ustate, instance_id_str)
                sa = ustate.instance_id_to_span_to_value.get(instance_id_str, {})
                if sa:
                    item_spans[user_id] = self._serialize_spans(sa)
                bd = ustate.instance_id_to_behavioral_data.get(instance_id_str, {})
                if bd:
                    item_behavioral[user_id] = self._serialize_behavioral(bd)
                nothing = _nothing_schemes(ustate, instance_id_str)
                if nothing:
                    item_nothing[user_id] = nothing

            if not item_annotations and not item_spans and not item_nothing:
                return False

            agreement_scores = self._compute_agreement(
                item_annotations, scheme_names, item_nothing, item_spans)
            overall = self._compute_overall_agreement(agreement_scores)
            agreed = self._agreed(overall, item_annotations, scheme_names,
                                  item_spans, item_nothing)
            audit = agreed and self._in_audit_sample(instance_id_str)
            if not self.adj_config.show_all_items and agreed and not audit:
                return False

            existing = self.queue.get(instance_id_str)
            self.queue[instance_id_str] = AdjudicationItem(
                instance_id=instance_id_str,
                annotations=item_annotations,
                span_annotations=item_spans,
                behavioral_data=item_behavioral,
                agreement_scores=agreement_scores,
                overall_agreement=overall,
                num_annotators=len(annotators),
                status=existing.status if existing else "pending",
                assigned_adjudicator=existing.assigned_adjudicator if existing else None,
                annotator_origins=item_origins,
                nothing_here=item_nothing,
                rationales=self._rationales(usm, instance_id_str, annotators),
                audit=audit,
            )
            # %s, not %.3f: overall is None when no scheme had a comparable
            # value, and a format error inside logging is swallowed (or, under
            # pytest's handler, raised and then hidden by the caller).
            self.logger.info(
                "Auto-routed item %s into adjudication queue (overall agreement=%s, "
                "threshold=%s, annotators=%d)",
                instance_id_str,
                "n/a" if overall is None else f"{overall:.3f}",
                self.adj_config.agreement_threshold, len(annotators),
            )
            return True

    def _serialize_labels(self, label_data: Dict, user_state=None,
                          instance_id: Optional[str] = None) -> Dict[str, Any]:
        """Convert label annotation data to serializable dict.

        Delegates to :func:`annotation_values.group_by_schema` so adjudication
        and the IAA dispatcher share one definition of how the flat
        ``{Label: value}`` container regroups by schema. With the annotator's
        state, a pairwise answer is put in data order, as the IAA report reads
        it: under ``randomize_order`` the stored letter is the screen position.
        """
        grouped = annotation_values.group_by_schema(label_data)
        getter = getattr(user_state, "get_presentation_order", None)
        if not callable(getter) or instance_id is None:
            return grouped
        from potato.server_utils.presentation_order import source_oriented
        try:
            orders = getter(instance_id)
        except Exception:
            return grouped
        return source_oriented(self.config.get("annotation_schemes") or [],
                               grouped, orders)

    def _serialize_spans(self, span_data: Dict) -> List[Dict]:
        """Convert span annotation data to serializable list."""
        spans = []
        for key, value in span_data.items():
            entry = key.to_dict() if callable(getattr(key, 'to_dict', None)) else None
            if isinstance(entry, dict):
                # The stored span's own serialization, so the adjudicator sees
                # everything the annotator set: its other parts, its entity
                # link and its attributes. A hand-picked subset dropped all
                # three. `target_field` stays present (None when unset), as
                # the adjudication page reads it on every span.
                entry.setdefault("target_field", None)
                entry.setdefault("title", "")
                spans.append(entry)
            elif hasattr(key, 'get_schema'):
                spans.append({
                    "schema": key.get_schema(),
                    "name": key.get_name(),
                    "title": key.get_title() if hasattr(key, 'get_title') else "",
                    "start": key.get_start(),
                    "end": key.get_end(),
                    "id": key.get_id(),
                    "target_field": key.get_target_field() if hasattr(key, 'get_target_field') else None,
                })
            elif isinstance(value, dict):
                spans.append(value)
        return spans

    def _serialize_behavioral(self, bd) -> Dict:
        """Convert behavioral data to serializable dict."""
        if hasattr(bd, 'to_dict'):
            return bd.to_dict()
        elif isinstance(bd, dict):
            return bd
        return {}

    def _compute_agreement(
        self, item_annotations: Dict[str, Dict], scheme_names: List[str],
        item_nothing: Optional[Dict[str, List[str]]] = None,
        item_spans: Optional[Dict[str, List[Dict]]] = None,
    ) -> Dict[str, float]:
        """
        Compute per-schema agreement for an item.

        Uses simple percentage agreement (proportion of annotators who chose
        the most common label). For more sophisticated metrics, simpledorff
        can be used but requires multiple items.

        Returns:
            Dict mapping schema_name to agreement score (0.0 - 1.0)
        """
        agreement_scores = {}
        # Defensive: this is reachable from code paths (and tests) that build a
        # manager without a full config. An unknown schema falls through to the
        # categorical path below, which is the pre-existing behaviour.
        own_config = getattr(self, "config", None) or {}
        scheme_by_name = {s.get("name"): s
                          for s in (own_config.get("annotation_schemes") or [])
                          if isinstance(s, dict)}

        for schema in scheme_names:
            scheme_def = scheme_by_name.get(schema)

            # Schemas with no defined notion of agreement are OMITTED, not
            # scored. Image annotation used to fall through to the branch below
            # and collapse to frozenset({"_data"}) for every annotator, so two
            # people who agreed on nothing scored 1.0 and no image item could
            # ever be routed for review.
            if scheme_def is not None and not annotation_values.is_comparable(scheme_def):
                continue

            if scheme_def is not None and annotation_values.supports_geometry(scheme_def):
                score = self._geometry_agreement(item_annotations, schema, scheme_def,
                                                 item_nothing)
                if score is not None:
                    agreement_scores[schema] = score
                continue

            # One reader for "what did this annotator answer", shared with the
            # exporter and /admin/iaa. Adjudication used to collapse any dict
            # to its key set, which is the answer only for the
            # {label: label} types: a constant_sum's keys are its options,
            # identical for every annotator, so three different distributions
            # scored 1.0 and the item was never routed.
            values = []
            for user_id, user_annots in item_annotations.items():
                if schema in user_annots:
                    values.append(
                        annotation_values.comparable_value(
                            scheme_def if scheme_def is not None
                            else {"name": schema},
                            user_annots[schema]))
            # A timeline compares as its segment list, so "Nothing to mark
            # here" is the empty one.
            if scheme_def is not None and annotation_values.supports_temporal(scheme_def):
                values += _nothing_as_empty(item_annotations, item_nothing, schema)

            if len(values) < 2:
                continue

            # Compute pairwise agreement (percentage)
            agree_count = 0
            total_pairs = 0
            for i in range(len(values)):
                for j in range(i + 1, len(values)):
                    total_pairs += 1
                    if values[i] == values[j]:
                        agree_count += 1

            agreement_scores[schema] = (
                agree_count / total_pairs if total_pairs > 0 else 1.0
            )

        # A scheme left without a score (spans, links, the marking types with
        # no distance) can still be scored where "Nothing to mark here" was
        # answered: two ticks agree, and a tick against marks does not. Two
        # sets of marks are not compared here, as before.
        for schema in scheme_names:
            if schema in agreement_scores:
                continue
            score = _nothing_agreement(item_annotations, item_spans or {},
                                       item_nothing or {}, schema,
                                       scheme_by_name.get(schema))
            if score is not None:
                agreement_scores[schema] = score

        return agreement_scores

    def _geometry_agreement(self, item_annotations: Dict[str, Dict],
                            schema: str, scheme_def: dict,
                            item_nothing: Optional[Dict[str, List[str]]] = None,
                            ) -> Optional[float]:
        """
        Mean pairwise geometry agreement for one image schema on one item.

        Compares actual shapes: 1 - distance, where distance accounts for both
        boundary overlap and unmatched instances, so an annotator who misses
        half the objects scores low even if their boxes are pixel-perfect.
        """
        values = [
            annotation_values.comparable_value(scheme_def, annots[schema])
            for annots in item_annotations.values()
            if schema in annots
        ]
        values += _nothing_as_empty(item_annotations, item_nothing, schema)
        if len(values) < 2:
            return None

        scores = []
        for i in range(len(values)):
            for j in range(i + 1, len(values)):
                d = annotation_values.distance(scheme_def, values[i], values[j])
                if d is not None:
                    scores.append(1.0 - d)

        return sum(scores) / len(scores) if scores else None

    def _compute_overall_agreement(self, agreement_scores: Dict[str, float]
                                   ) -> Optional[float]:
        """
        Overall agreement as the mean of the schemas that HAVE a score, or
        None when none does.

        Schemas omitted by ``_compute_agreement`` (no defined notion of
        agreement) are absent from this dict and so are excluded here rather
        than silently counted as perfect. An item with no scored schema at all
        (span-only, or every schema answered once) used to score 1.0, which
        passed the threshold, so it never reached the queue.
        """
        if not agreement_scores:
            return None
        return sum(agreement_scores.values()) / len(agreement_scores)

    def get_queue(
        self,
        adjudicator_id: Optional[str] = None,
        filter_status: Optional[str] = None,
        refresh: bool = False,
    ) -> List[AdjudicationItem]:
        """
        Get the adjudication queue, optionally filtered by status.

        Args:
            adjudicator_id: Optional adjudicator to filter by assignment
            filter_status: Optional status filter ("pending", "completed", etc.)

            refresh: Rescan every item now, whatever the queue's age

        Returns:
            List of AdjudicationItem objects
        """
        with self._lock:
            self._ensure_queue(refresh)

            items = list(self.queue.values())

            if filter_status:
                items = [i for i in items if i.status == filter_status]

            # Sort: pending first, then by agreement (lowest first), with
            # unscored items ahead of every scored one
            items.sort(key=lambda x: (
                0 if x.status == "pending" else 1 if x.status == "in_progress" else 2,
                -1.0 if x.overall_agreement is None else x.overall_agreement,
            ))

            return items

    def open_item(self, instance_id: str,
                  adjudicator_id: str) -> Optional[AdjudicationItem]:
        """The queue entry, recorded as open by this adjudicator.

        A rescan removes a pending item whose annotators came to agree,
        unless it is assigned. Nothing assigned an item on opening, so the
        item an adjudicator was deciding could vanish from under them at the
        next queue read. Opening another item or skipping it releases it.
        """
        with self._lock:
            item = self.get_item(instance_id)
            if item is None:
                return None
            # One open item per adjudicator: moving to another item, or
            # leaving the page and coming back, releases the last one, or
            # every item they had ever clicked would stay pinned.
            for other_id, other in self.queue.items():
                if (other is not item and other.assigned_adjudicator == adjudicator_id
                        and other_id not in self.decisions):
                    other.assigned_adjudicator = None
            if (not item.assigned_adjudicator
                    and str(instance_id) not in self.decisions):
                item.assigned_adjudicator = adjudicator_id
            return item

    def get_item(self, instance_id: str) -> Optional[AdjudicationItem]:
        """
        Get full item data for adjudication.

        Args:
            instance_id: The instance ID to retrieve

        Returns:
            AdjudicationItem or None if not in queue
        """
        with self._lock:
            if not self._queue_built:
                self.build_queue()
            return self.queue.get(str(instance_id))

    def get_item_text(self, instance_id: str) -> str:
        """Get the text content for an item."""
        from potato.item_state_management import get_item_state_manager

        ism = get_item_state_manager()
        item = ism.find_item(instance_id)
        if item:
            # Use text_key from config if available
            text_key = self.config.get("item_properties", {}).get("text_key", "text")
            data = item.get_data()
            if isinstance(data, dict) and text_key in data:
                return data[text_key]
            return item.get_text()
        return ""

    def get_item_data(self, instance_id: str) -> Dict[str, Any]:
        """Get the full raw data for an item."""
        from potato.item_state_management import get_item_state_manager

        ism = get_item_state_manager()
        item = ism.find_item(instance_id)
        if item:
            data = item.get_data()
            if isinstance(data, dict):
                return data
            return {"text": str(data)}
        return {}

    def get_next_item(self, adjudicator_id: str) -> Optional[AdjudicationItem]:
        """Get the next pending item for an adjudicator."""
        items = self.get_queue(filter_status="pending")
        if items:
            return items[0]
        return None

    def skip_item(self, instance_id: str, adjudicator_id: str) -> bool:
        """Mark an item as skipped."""
        with self._lock:
            item = self.queue.get(str(instance_id))
            if item:
                item.status = "skipped"
                # Released: open_item assigned it so a rescan would not take
                # it away mid-decision, and a skip ends that.
                if str(instance_id) not in self.decisions:
                    item.assigned_adjudicator = None
                return True
            return False

    def submit_decision(self, decision: AdjudicationDecision) -> bool:
        """
        Submit an adjudication decision.

        Args:
            decision: The AdjudicationDecision to save

        Returns:
            True if successful
        """
        with self._lock:
            instance_id = str(decision.instance_id)
            # Only in a study with machine raters. Elsewhere every entry would
            # read "human", and recording it would add a column to every
            # all-human study's adjudication export for no information.
            if not decision.source_origins and self._has_machine_raters(instance_id):
                decision.source_origins = self._source_origins(instance_id, decision)
            # From the queue, never the request: whether an item was an audit
            # is the server's draw, and the audit error rate is computed
            # from these flags.
            queued_item = self.queue.get(instance_id)
            decision.audit = bool(queued_item and queued_item.audit)
            self.decisions[instance_id] = decision

            # Update queue status
            if instance_id in self.queue:
                self.queue[instance_id].status = "completed"
                self.queue[instance_id].assigned_adjudicator = decision.adjudicator_id

            # Persist to disk
            self._save_decisions()

            self.logger.info(
                f"Adjudication decision saved for {instance_id} "
                f"by {decision.adjudicator_id}"
            )
        # Outside the lock: the engine may read the queue back.
        from potato.labeling_engine.integration.hooks import on_adjudication
        on_adjudication(decision)
        from potato.trace_ingestion.writeback import on_adjudication as writeback_on_adjudication
        writeback_on_adjudication(decision, self.config)
        from potato.media.monai_loop import on_adjudication as monai_on_adjudication
        monai_on_adjudication(decision)
        return True

    def _has_machine_raters(self, instance_id: str) -> bool:
        """True when the study declares machine raters or this item has one."""
        from potato.annotator_origin import parse_machine_annotators
        queued = self.queue.get(instance_id)
        return bool(parse_machine_annotators(self.config)
                    or (queued and queued.annotator_origins))

    def _source_origins(self, instance_id: str,
                        decision: AdjudicationDecision) -> Dict[str, str]:
        """What produced each schema's final answer, per schema.

        Two cases. When ``decision.source`` names an annotator -- the
        adjudicator adopted that person's or tool's answer -- the entry is
        ``describe()`` of that annotator: "human", or e.g. "pipeline_a 2.1.0 db
        refdb-2024-03 (tool)". When the adjudicator chose the value
        themselves, which is what the radio form always records, the entry
        lists every annotator who had given that same value, joined with
        "; ". A final label that only two tools sharing a database ever gave
        is a different finding from one three curators gave, and ``source``
        alone ("adjudicator") says neither. A value nobody gave, or a merged
        answer, gets no entry.

        Recorded now, while the declarations that produced it are current.
        Caller holds the lock.
        """
        from potato.annotator_origin import describe

        queued = self.queue.get(instance_id)
        known = dict(queued.annotator_origins) if queued else {}
        answers = dict(queued.annotations) if queued else {}
        usm_box: List[Any] = []

        def origin(author: str) -> Optional[str]:
            if author in known:
                return known[author]
            # Leave it out rather than guess "human" when the author's state
            # cannot be read (offline tooling, a deleted user):
            # describe(None) would say human.
            try:
                if not usm_box:
                    from potato.user_state_management import get_user_state_manager
                    usm_box.append(get_user_state_manager())
                state = usm_box[0].get_user_state(author)
            except Exception:
                return None
            if state is None:
                return None
            known[author] = describe(state)
            return known[author]

        sources = decision.source if isinstance(decision.source, dict) else {}
        out: Dict[str, str] = {}
        for schema, value in (decision.label_decisions or {}).items():
            author = sources.get(schema)
            if isinstance(author, str) and author and author not in (
                    "adjudicator", "merged"):
                described = origin(author)
                if described:
                    out[schema] = described
                continue
            if author == "merged":
                continue
            chosen = _answer_set(value)
            if not chosen:
                continue
            agreeing = sorted({
                d for user, ans in answers.items()
                if isinstance(ans, dict) and _answer_set(ans.get(schema)) == chosen
                for d in [origin(user)] if d
            })
            if agreeing:
                out[schema] = "; ".join(agreeing)
        return out

    def get_stats(self) -> Dict[str, Any]:
        """Get adjudication progress statistics."""
        with self._lock:
            self._ensure_queue()

            total = len(self.queue)
            completed = sum(
                1 for i in self.queue.values() if i.status == "completed"
            )
            pending = sum(
                1 for i in self.queue.values() if i.status == "pending"
            )
            skipped = sum(
                1 for i in self.queue.values() if i.status == "skipped"
            )
            in_progress = sum(
                1 for i in self.queue.values() if i.status == "in_progress"
            )

            scored = [i.overall_agreement for i in self.queue.values()
                      if i.overall_agreement is not None]
            avg_agreement = sum(scored) / len(scored) if scored else None

            # Per-adjudicator stats
            adjudicator_stats = defaultdict(lambda: {"completed": 0, "total_time_ms": 0})
            for decision in self.decisions.values():
                adj_id = decision.adjudicator_id
                adjudicator_stats[adj_id]["completed"] += 1
                adjudicator_stats[adj_id]["total_time_ms"] += decision.time_spent_ms

            return {
                "total": total,
                "completed": completed,
                "pending": pending,
                "skipped": skipped,
                "in_progress": in_progress,
                "completion_rate": completed / total if total > 0 else 0.0,
                "avg_agreement": avg_agreement,
                "adjudicator_stats": dict(adjudicator_stats),
            }

    def get_decision(self, instance_id: str) -> Optional[AdjudicationDecision]:
        """Get the decision for an item, if one exists."""
        return self.decisions.get(str(instance_id))

    # ------------------------------------------------------------------
    # Phase 3: Similarity integration
    # ------------------------------------------------------------------

    def _precompute_similarities(self) -> None:
        """Precompute embeddings for all items in the item state manager."""
        if not self.similarity_engine or not self.similarity_engine.enabled:
            return

        from potato.item_state_management import get_item_state_manager

        try:
            ism = get_item_state_manager()
            item_texts = {}
            for instance_id, item in ism.iter_items():
                text = self.get_item_text(str(instance_id))
                if text:
                    item_texts[str(instance_id)] = text

            if item_texts:
                count = self.similarity_engine.precompute_embeddings(item_texts)
                self.logger.info(f"Precomputed {count} similarity embeddings")
        except Exception as e:
            self.logger.error(f"Error precomputing similarities: {e}")

    def get_similar_items(
        self, instance_id: str, include_metadata: bool = True
    ) -> List[Dict[str, Any]]:
        """
        Get similar items for a given instance, enriched with queue metadata.

        Args:
            instance_id: The reference instance ID
            include_metadata: Whether to include decision/consensus data

        Returns:
            List of dicts with instance_id, similarity, and optional metadata
        """
        if not self.similarity_engine or not self.similarity_engine.enabled:
            return []

        similar = self.similarity_engine.find_similar(instance_id)
        results = []

        for other_id, score in similar:
            entry = {
                "instance_id": other_id,
                "similarity": round(score, 4),
                "text_preview": self.similarity_engine.text_cache.get(
                    other_id, ""
                ),
            }

            if include_metadata:
                queue_item = self.queue.get(other_id)
                decision = self.decisions.get(other_id)

                entry["in_queue"] = queue_item is not None
                entry["status"] = queue_item.status if queue_item else None
                entry["overall_agreement"] = (
                    queue_item.overall_agreement if queue_item else None
                )

                if decision:
                    entry["decision"] = "completed"
                    entry["consensus_label"] = None
                else:
                    entry["decision"] = None
                    if queue_item:
                        entry["consensus_label"] = self._get_consensus_label(
                            queue_item
                        )
                    else:
                        entry["consensus_label"] = None

            results.append(entry)

        return results

    @staticmethod
    def _label_string(val: Any) -> str:
        """One comparable string for a stored answer."""
        if isinstance(val, dict):
            # Multiselect: the selected options, sorted
            selected = sorted(
                k for k, v in val.items()
                if v is True or v == "true" or v == 1
            )
            return ", ".join(selected) if selected else str(val)
        return str(val)

    def _consensus_schema(self, item: AdjudicationItem) -> Optional[str]:
        """The schema consensus is taken on: the first, in sorted order, that
        anyone answered. Sorted, so every annotator is compared on the same
        schema whatever order their answers were stored in."""
        names = {name for ua in item.annotations.values()
                 for name, val in ua.items() if val is not None}
        # "Nothing to mark here" answers a schema too.
        names |= {name for ticked in (item.nothing_here or {}).values()
                  for name in ticked}
        return min(names) if names else None

    def _get_consensus_label(self, item: AdjudicationItem,
                             schema_name: Optional[str] = None) -> Optional[str]:
        """
        The strict majority label on one schema, or None when there is none.

        A tied vote has no consensus. ``Counter.most_common`` used to break
        the tie by insertion order, which follows set iteration, so with two
        disagreeing annotators -- the usual queue item -- the "consensus" was
        whoever iterated first, and flipped with the hash seed.
        """
        if not item.annotations and not item.nothing_here:
            return None
        if schema_name is None:
            schema_name = self._consensus_schema(item)
        if schema_name is None:
            return None
        # "Nothing to mark here" is a vote, unless the annotator also stored
        # marks for the schema, which are then their answer.
        values = []
        for user_id in set(item.annotations) | set(item.nothing_here or {}):
            ua = item.annotations.get(user_id) or {}
            ticked = schema_name in ((item.nothing_here or {}).get(user_id) or ())
            marks = _has_marks(item.annotations, item.span_annotations or {},
                               user_id, schema_name, None)
            if ticked and not marks:
                values.append(NOTHING_HERE_LABEL)
            elif ua.get(schema_name) is not None:
                values.append(self._label_string(ua[schema_name]))
            elif marks:
                # Spans have no label to show, but they are a vote against
                # "nothing".
                values.append(_SPANS_VOTE)
        if not values:
            return None
        ranked = Counter(values).most_common(2)
        if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
            return None
        return None if ranked[0][0] == _SPANS_VOTE else ranked[0][0]

    # ------------------------------------------------------------------
    # Phase 3: Behavioral signal analysis
    # ------------------------------------------------------------------

    def get_annotator_signals(
        self, user_id: str, instance_id: str
    ) -> Dict[str, Any]:
        """
        Compute per-annotator quality signals for a specific item.

        Returns:
            Dict with user_id, instance_id, flags list, and metrics dict
        """
        flags = []
        metrics = {}

        instance_id = str(instance_id)
        item = self.queue.get(instance_id)
        if not item:
            return {"user_id": user_id, "instance_id": instance_id,
                    "flags": [], "metrics": {}}

        # Get behavioral data for this user on this item
        bd = item.behavioral_data.get(user_id, {})
        if hasattr(bd, 'to_dict'):
            bd = bd.to_dict()

        total_time = bd.get("total_time_ms", 0)
        metrics["total_time_ms"] = total_time

        # 1. Speed z-score vs user's typical time
        user_times = self._get_user_times(user_id)
        if len(user_times) >= 3 and total_time > 0:
            mean_time = sum(user_times) / len(user_times)
            std_time = math.sqrt(
                sum((t - mean_time) ** 2 for t in user_times) / len(user_times)
            )
            if std_time > 0:
                z_score = (total_time - mean_time) / std_time
                metrics["speed_z_score"] = round(z_score, 2)
                if z_score < -2.0:
                    flags.append({
                        "type": "unusually_fast",
                        "severity": "high",
                        "message": f"Annotation time ({total_time}ms) is {abs(z_score):.1f} std devs below average"
                    })

        # 2. Fast decision warning
        fast_threshold = self.adj_config.fast_decision_warning_ms
        if fast_threshold > 0 and 0 < total_time < fast_threshold:
            flags.append({
                "type": "fast_decision",
                "severity": "medium",
                "message": f"Decision made in {total_time}ms (below {fast_threshold}ms threshold)"
            })

        # 3. Annotation change count
        raw_changes = bd.get("annotation_changes", [])
        change_count = len(raw_changes) if isinstance(raw_changes, list) else int(raw_changes or 0)
        metrics["annotation_changes"] = change_count
        if change_count > 5:
            flags.append({
                "type": "excessive_changes",
                "severity": "medium",
                "message": f"Made {change_count} annotation changes on this item"
            })

        # 4. Historical agreement rate with consensus
        agreement_rate = self._compute_user_agreement_rate(user_id)
        if agreement_rate is not None:
            metrics["agreement_rate"] = round(agreement_rate, 3)
            if agreement_rate < 0.4:
                flags.append({
                    "type": "low_agreement",
                    "severity": "high",
                    "message": f"Agreement rate with consensus: {agreement_rate:.0%}"
                })

        # 5. Similar item consistency
        if self.similarity_engine and self.similarity_engine.enabled:
            inconsistencies = self._check_similar_item_consistency(
                user_id, instance_id
            )
            metrics["similar_item_inconsistencies"] = inconsistencies
            if inconsistencies > 0:
                flags.append({
                    "type": "similar_item_inconsistency",
                    "severity": "medium",
                    "message": f"Different label on {inconsistencies} similar item(s)"
                })

        return {
            "user_id": user_id,
            "instance_id": instance_id,
            "flags": flags,
            "metrics": metrics,
        }

    def _get_user_times(self, user_id: str) -> List[float]:
        """Collect all annotation times for a user across queue items."""
        times = []
        for item in self.queue.values():
            bd = item.behavioral_data.get(user_id, {})
            if hasattr(bd, 'to_dict'):
                bd = bd.to_dict()
            t = bd.get("total_time_ms", 0)
            if t > 0:
                times.append(t)
        return times

    def _compute_user_agreement_rate(self, user_id: str) -> Optional[float]:
        """
        Compute how often a user agrees with the consensus across all items.

        Returns:
            Float 0-1 or None if insufficient data (needs >= 3 items)
        """
        agree_count = 0
        total_count = 0

        for item in self.queue.values():
            if user_id not in item.annotations:
                continue

            schema_name = self._consensus_schema(item)
            consensus = self._get_consensus_label(item, schema_name)
            if consensus is None:
                continue
            val = item.annotations[user_id].get(schema_name)
            if val is None:
                continue
            if self._label_string(val) == consensus:
                agree_count += 1
            total_count += 1

        if total_count < 3:
            return None

        return agree_count / total_count

    def _check_similar_item_consistency(
        self, user_id: str, instance_id: str
    ) -> int:
        """
        Check if user's label on similar items (>0.8 similarity) is consistent.

        Returns:
            Count of similar items where user's label differs
        """
        if not self.similarity_engine:
            return 0

        similar = self.similarity_engine.find_similar(instance_id)
        if not similar:
            return 0

        # Get user's label on the current item
        item = self.queue.get(instance_id)
        if not item or user_id not in item.annotations:
            return 0

        user_annots = item.annotations[user_id]
        current_label = None
        current_schema = None
        for schema_name, val in user_annots.items():
            current_schema = schema_name
            if isinstance(val, dict):
                selected = sorted(
                    k for k, v in val.items()
                    if v is True or v == "true" or v == 1
                )
                current_label = ", ".join(selected) if selected else str(val)
            else:
                current_label = str(val)
            break

        if current_label is None:
            return 0

        inconsistencies = 0
        for other_id, score in similar:
            if score < 0.8:
                break  # Results are sorted by score desc

            other_item = self.queue.get(other_id)
            if not other_item or user_id not in other_item.annotations:
                continue

            other_annots = other_item.annotations[user_id]
            other_val = other_annots.get(current_schema)
            if other_val is None:
                continue

            if isinstance(other_val, dict):
                selected = sorted(
                    k for k, v in other_val.items()
                    if v is True or v == "true" or v == 1
                )
                other_label = ", ".join(selected) if selected else str(other_val)
            else:
                other_label = str(other_val)

            if other_label != current_label:
                inconsistencies += 1

        return inconsistencies

    def _get_output_dir(self) -> str:
        """Get the adjudication output directory."""
        output_dir = self.config.get("output_annotation_dir", "annotation_output")
        adj_dir = os.path.join(output_dir, self.adj_config.output_subdir)
        os.makedirs(adj_dir, exist_ok=True)
        return adj_dir

    def _save_decisions(self) -> None:
        """Persist all decisions to disk."""
        try:
            adj_dir = self._get_output_dir()
            decisions_file = os.path.join(adj_dir, "decisions.json")

            data = {
                "decisions": [d.to_dict() for d in self.decisions.values()],
                "last_updated": datetime.now().isoformat(),
            }

            with open(decisions_file, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)

        except Exception as e:
            self.logger.error(f"Failed to save adjudication decisions: {e}")

    def _load_decisions(self) -> None:
        """Load previously saved decisions from disk."""
        try:
            output_dir = self.config.get("output_annotation_dir", "annotation_output")
            adj_dir = os.path.join(output_dir, self.adj_config.output_subdir)
            decisions_file = os.path.join(adj_dir, "decisions.json")

            if not os.path.exists(decisions_file):
                return

            with open(decisions_file, "r", encoding="utf-8") as f:
                data = json.load(f)

            for d in data.get("decisions", []):
                decision = AdjudicationDecision.from_dict(d)
                self.decisions[decision.instance_id] = decision

            self.logger.info(
                f"Loaded {len(self.decisions)} previous adjudication decisions"
            )

        except Exception as e:
            self.logger.warning(f"Failed to load adjudication decisions: {e}")

    def generate_final_dataset(self) -> List[Dict[str, Any]]:
        """
        Generate the final dataset by merging unanimous agreements
        and adjudication decisions.

        Returns:
            List of item dicts with final labels and provenance
        """
        from potato.user_state_management import get_user_state_manager
        from potato.item_state_management import get_item_state_manager

        usm = get_user_state_manager()
        ism = get_item_state_manager()

        annotation_schemes = self.config.get("annotation_schemes", [])
        scheme_names = [s.get("name", "") for s in annotation_schemes]
        results = []

        for instance_id, item in ism.iter_items():
            instance_id_str = str(instance_id)
            result = {
                "instance_id": instance_id_str,
                "item_data": item.get_data() if hasattr(item, 'get_data') else {},
            }

            # Check if we have an adjudication decision
            decision = self.decisions.get(instance_id_str)
            if decision:
                result["labels"] = decision.label_decisions
                result["spans"] = decision.span_decisions
                result["source"] = "adjudicated"
                result["adjudicator"] = decision.adjudicator_id
                result["confidence"] = decision.confidence
                result["provenance"] = decision.source
                if decision.source_origins:
                    result["source_origins"] = decision.source_origins
                if decision.nothing_here:
                    result["nothing_here"] = list(decision.nothing_here)
                results.append(result)
                continue

            # Check for unanimous agreement
            annotators = ism.instance_annotators.get(instance_id, set())
            annotators = {
                u for u in annotators
                if u not in self.adj_config.adjudicator_users
            }

            if len(annotators) < 2:
                continue

            # Collect annotations
            annotations = {}
            nothing = {}
            # Schemes each annotator marked in the span, link and event
            # stores, which the label store does not hold.
            marked = {}
            for user_id in annotators:
                user_state = usm.get_user_state(user_id)
                if not user_state:
                    continue
                labels = user_state.instance_id_to_label_to_value.get(
                    instance_id_str, {}
                )
                if labels:
                    annotations[user_id] = self._serialize_labels(
                        labels, user_state, instance_id_str)
                ticked = _nothing_schemes(user_state, instance_id_str)
                if ticked:
                    nothing[user_id] = ticked
                marked[user_id] = _marked_schemes(user_state, instance_id_str)

            if not annotations and not nothing:
                continue

            # Check for unanimity per schema. "Nothing to mark here" is an
            # answer: a tick against another annotator's marks is a
            # disagreement, and ticks all round are agreement on no marks.
            # Marks stored beside a tick are that annotator's answer. Spans,
            # links and events are not compared with each other (as before),
            # only with a tick.
            unanimous_labels = {}
            unanimous_nothing = []
            is_unanimous = True
            scheme_by_name = {sc.get("name"): sc for sc in annotation_schemes
                              if isinstance(sc, dict)}
            for schema in scheme_names:
                values = []
                store_marks = False
                for user_id in set(annotations) | set(nothing) | set(marked):
                    user_annots = annotations.get(user_id) or {}
                    if schema in (marked.get(user_id) or ()):
                        store_marks = True
                    elif (schema in (nothing.get(user_id) or ())
                          and not _has_marks(annotations, {}, user_id, schema,
                                             scheme_by_name.get(schema))):
                        values.append(_NOTHING_VALUE)
                    elif schema in user_annots:
                        values.append(json.dumps(user_annots[schema], sort_keys=True))

                if store_marks:
                    if _NOTHING_VALUE in values:
                        is_unanimous = False
                    continue

                if len(values) < 2:
                    continue

                if len(set(values)) != 1:
                    is_unanimous = False
                elif values[0] == _NOTHING_VALUE:
                    unanimous_nothing.append(schema)
                else:
                    unanimous_labels[schema] = json.loads(values[0])

            if is_unanimous and (unanimous_labels or unanimous_nothing):
                result["labels"] = unanimous_labels
                if unanimous_nothing:
                    result["nothing_here"] = sorted(unanimous_nothing)
                # Four tools agreeing is not unanimity in the human sense.
                # Pipelines that share a reference database make the same
                # mistake together, so their agreement is evidence about their
                # inputs rather than about the answer. A study with no declared
                # machine rater keeps the value it has always written, because
                # renaming it for everyone would break the export contract for
                # projects this feature does not concern.
                from potato.annotator_origin import is_machine
                kinds = {
                    "machine" if is_machine(usm.get_user_state(u)) else "human"
                    for u in set(annotations) | set(nothing)
                }
                if kinds == {"human"}:
                    result["source"] = "unanimous"
                elif kinds == {"machine"}:
                    result["source"] = "unanimous_machine"
                else:
                    result["source"] = "unanimous_mixed"
                result["num_annotators"] = len(annotators)
                results.append(result)
            else:
                settled = None
                if (self.adj_config.consensus == "majority" and not nothing
                        and not any(marked.values())):
                    settled = self._majority_labels(annotations, scheme_names)
                if settled is not None:
                    labels, voters = settled
                    from potato.annotator_origin import is_machine
                    from potato.consensus import source_name
                    kinds = {"machine" if is_machine(usm.get_user_state(u))
                             else "human" for u in voters}
                    result["labels"] = labels
                    result["source"] = source_name("majority", kinds)
                else:
                    result["labels"] = {}
                    result["source"] = "unresolved"
                result["num_annotators"] = len(annotators)
                results.append(result)

        return results


def init_adjudication_manager(config: Dict[str, Any]) -> Optional[AdjudicationManager]:
    """Initialize the singleton AdjudicationManager."""
    global _ADJUDICATION_MANAGER

    with _ADJUDICATION_LOCK:
        if _ADJUDICATION_MANAGER is None:
            _ADJUDICATION_MANAGER = AdjudicationManager(config)

    return _ADJUDICATION_MANAGER


def get_adjudication_manager() -> Optional[AdjudicationManager]:
    """Get the singleton AdjudicationManager instance."""
    return _ADJUDICATION_MANAGER


def clear_adjudication_manager():
    """Clear the singleton (for testing)."""
    global _ADJUDICATION_MANAGER
    with _ADJUDICATION_LOCK:
        _ADJUDICATION_MANAGER = None


# ---------------------------------------------------------------------------
# Blind adjudication
# ---------------------------------------------------------------------------

#: Keys in an AdjudicationItem payload that are keyed by annotator id.
# ``annotator_origins`` is keyed by user id like the rest. Left out of this
# list, it sent the blinded adjudicator the real id of every declared machine.
_ANNOTATOR_KEYED = ("annotations", "span_annotations", "behavioral_data",
                    "annotator_origins", "nothing_here", "rationales")


def _answer_set(value: Any) -> frozenset:
    """A label answer as the set of labels it selects, for comparison.

    Annotators' answers arrive as ``{label: True}``; a decision holds a bare
    label, a list of labels, or the same dict. Anything else (a number, free
    text) compares as its string.
    """
    if value is None or value == "" or value == [] or value == {}:
        return frozenset()
    if isinstance(value, dict):
        return frozenset(str(k) for k, v in value.items() if v not in (False, None, "", 0))
    if isinstance(value, (list, tuple, set)):
        return frozenset(str(v) for v in value)
    return frozenset([str(value)])


def annotator_aliases(instance_id: str, user_ids) -> Dict[str, str]:
    """Map each annotator to a display alias for one item.

    ``show_annotator_names: false`` exists so the adjudicator's judgment is not
    coloured by who produced which answer. It was applied only in the browser
    (``config.show_annotator_names ? userId : 'Annotator'``) while both API
    endpoints shipped the addresses, so the blind came off in the network tab
    -- and the adjudicator is simultaneously the party being blinded and the
    party holding the session.

    The alias is stable for the item, because the panes group answers by
    annotator and a decision may be submitted, reloaded and revised. It is
    ordered by a hash of ``(instance_id, user_id)`` rather than by sorting,
    because sorted addresses put the same person first on every item and leak
    the alphabet.
    """
    ordered = sorted(
        (str(u) for u in user_ids),
        key=lambda u: hashlib.sha256(
            f"{instance_id}\x00{u}".encode("utf-8")).hexdigest())
    return {user_id: f"Annotator {n}"
            for n, user_id in enumerate(ordered, start=1)}


def blind_item_dict(item_dict: Dict[str, Any],
                    aliases: Dict[str, str]) -> Dict[str, Any]:
    """Re-key an item payload onto aliases, dropping any real id."""
    result = dict(item_dict)
    for key in _ANNOTATOR_KEYED:
        section = result.get(key)
        if isinstance(section, dict):
            result[key] = {aliases.get(user_id, "Annotator"): value
                           for user_id, value in section.items()}
    return result


def blind_annotator_signals(signals: Dict[str, Any],
                            aliases: Dict[str, str]) -> Dict[str, Any]:
    """Re-key annotator signals, including the ``user_id`` inside each value.

    The address was stated twice -- as the key and again in the body -- so
    re-keying alone would have left it on the wire.
    """
    blinded = {}
    for user_id, signal in signals.items():
        alias = aliases.get(user_id, "Annotator")
        if isinstance(signal, dict):
            signal = dict(signal)
            if "user_id" in signal:
                signal["user_id"] = alias
        blinded[alias] = signal
    return blinded


def unblind_user_id(value: Any, aliases: Dict[str, str]) -> Any:
    """Turn an alias back into the real annotator id.

    The adjudication UI records geometry decisions as ``{annotator, idx}``
    references, so whatever the API called an annotator comes back on submit.
    Without this the picks resolve against nothing and the adjudicator's chosen
    boxes are silently dropped from the stored decision.
    """
    if not isinstance(value, str):
        return value
    for real_id, alias in aliases.items():
        if alias == value:
            return real_id
    return value
