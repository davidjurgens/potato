"""
Quality Control Module

Quality control features for annotation projects:
- Attention Checks: Inject known-answer items to verify annotator engagement
- Gold Standards: Compare annotations against expert-labeled items for accuracy tracking
- Pre-annotation Support: Pre-fill forms with model predictions

The module integrates with ItemStateManager for item injection and UserStateManager
for tracking results.
"""

import json
import logging
import random
import threading
from datetime import datetime
import time
from typing import Dict, List, Optional, Any, Tuple, Set
from dataclasses import dataclass, field
from pathlib import Path
from collections import defaultdict, OrderedDict

from potato.server_utils.annotation_keys import (
    canonical_wire_answer,
    split_annotation_key,
)
from potato.server_utils.training_grading import (
    DEFAULT_GEOMETRY_TOLERANCE,
    geometry_answer_is_correct,
    looks_like_geometry,
)

logger = logging.getLogger(__name__)

# Singleton instance
_QUALITY_CONTROL_MANAGER = None
_QUALITY_CONTROL_LOCK = threading.Lock()


@dataclass
class AttentionCheckResult:
    """Result of an attention check evaluation."""
    item_id: str
    user_id: str
    passed: bool
    expected: Dict[str, Any]
    actual: Dict[str, Any]
    timestamp: datetime = field(default_factory=datetime.now)
    response_time_seconds: Optional[float] = None
    # Failed on speed rather than on content, so the admin page can tell the
    # two apart when explaining a block.
    too_fast: bool = False
    # The participant was shown a warning or block for this failure. From
    # then on the failure stands: the verdict told them the answer was wrong.
    notified: bool = False


@dataclass
class GoldStandardResult:
    """Result of a gold standard evaluation."""
    item_id: str
    user_id: str
    correct: bool
    gold_label: Dict[str, Any]
    user_response: Dict[str, Any]
    explanation: Optional[str] = None
    timestamp: datetime = field(default_factory=datetime.now)


@dataclass
class QualityControlConfig:
    """Configuration for quality control features."""
    # Attention checks config
    attention_checks_enabled: bool = False
    attention_items_file: Optional[str] = None
    attention_frequency: Optional[int] = None  # Insert one every N items
    attention_probability: Optional[float] = None  # OR probability per item
    attention_min_response_time: float = 0.0  # Minimum seconds (flag fast responses)
    attention_warn_threshold: int = 2
    attention_warn_message: str = "Please read items carefully before answering."
    attention_block_threshold: int = 5
    attention_block_message: str = "You have been blocked due to too many incorrect attention check responses."

    # Gold standards config
    gold_standards_enabled: bool = False
    gold_items_file: Optional[str] = None
    gold_mode: str = "mixed"  # training, mixed, separate
    gold_frequency: Optional[int] = None
    gold_min_accuracy: float = 0.7
    gold_evaluation_count: int = 10
    #: `accuracy.on_below_threshold`: what happens when an annotator's gold
    #: accuracy falls under `min_threshold`. "flag" lists them for the admin
    #: and nothing else; "block" also stops them, as attention checks do.
    gold_on_below_threshold: str = "flag"
    gold_block_message: str = ("Your answers on the quality-check items did not "
                               "reach the accuracy this study requires, so no "
                               "more items will be assigned to you.")
    gold_show_correct_answer: bool = False  # Default to silent (admin-only tracking)
    gold_show_explanation: bool = False     # Default to silent (admin-only tracking)

    # Auto-promotion: items become gold standards when annotators agree
    gold_auto_promote_enabled: bool = False
    gold_auto_promote_min_annotators: int = 3  # Minimum annotators before checking
    gold_auto_promote_agreement: float = 1.0   # Agreement threshold (1.0 = unanimous)

    # Drawn answers (image annotation) are graded by overlap, not equality.
    # The minimum IoU at which a user's shape counts as matching a gold shape.
    # 0.5 matches the Pascal VOC / COCO detection convention and the default
    # used for training practice questions.
    geometry_iou_tolerance: float = 0.5

    # Pre-annotation config
    pre_annotation_enabled: bool = False
    pre_annotation_field: str = "predictions"
    pre_annotation_predictions_file: Optional[str] = None
    pre_annotation_allow_modification: bool = True
    pre_annotation_show_confidence: bool = False
    #: `highlight_low_confidence`: pre-filled answers whose confidence is
    #: below this are marked on the page. None (the key unset) marks nothing.
    pre_annotation_highlight_threshold: Optional[float] = None


def _naive_local(when: datetime) -> datetime:
    """``when`` as a naive local time, the form Potato records results in."""
    return when.astimezone().replace(tzinfo=None) if when.tzinfo else when


class QualityControlManager:
    """
    Manages quality control features including attention checks, gold standards,
    and pre-annotation support.
    """

    def __init__(self, config: Dict[str, Any], base_dir: str):
        """
        Initialize the quality control manager.

        Args:
            config: The full application configuration
            base_dir: Base directory for resolving file paths
        """
        self.config = config
        self.base_dir = base_dir
        self.logger = logging.getLogger(__name__)
        self._lock = threading.RLock()

        # Parse configuration
        self.qc_config = self._parse_config(config)

        # Attention check data
        self.attention_items: List[Dict] = []
        self.attention_expected: Dict[str, Dict[str, Any]] = {}  # item_id -> expected_answer
        self.attention_results: Dict[str, List[AttentionCheckResult]] = defaultdict(list)  # user_id -> results
        # Users who crossed the block threshold. Kept apart from the results
        # so a block cannot be undone by re-answering the check that caused it.
        self.blocked_users: Set[str] = set()
        self.user_items_since_attention: Dict[str, int] = defaultdict(int)  # user_id -> count
        self.user_items_since_gold: Dict[str, int] = defaultdict(int)  # user_id -> count
        # Items already counted per user, so re-saving one item (every Next
        # click saves) does not advance the attention/gold cadence again.
        self.user_counted_items: Dict[str, Set[str]] = defaultdict(set)
        #: (user_id, instance_id) -> monotonic clock reading when the SERVER
        #: handed the item over. `min_response_time` used to be checked against
        #: `response_time_seconds` out of the request body, which is a number
        #: supplied by the party being measured -- see `record_item_served`.
        self._served_at: "OrderedDict[Tuple[str, str], float]" = OrderedDict()

        # Gold standard data
        self.gold_items: List[Dict] = []
        self.gold_labels: Dict[str, Dict[str, Any]] = {}  # item_id -> gold_label
        self.gold_explanations: Dict[str, str] = {}  # item_id -> explanation
        self.gold_results: Dict[str, List[GoldStandardResult]] = defaultdict(list)  # user_id -> results
        #: Annotators already logged as under `accuracy.min_threshold`, so the
        #: warning fires on the crossing rather than on every later gold item.
        self._gold_below_threshold: Set[str] = set()
        #: Annotators stopped by `accuracy.on_below_threshold: block`. Kept
        #: apart from `blocked_users` (attention checks), so turning one
        #: mechanism off in the config lifts only the blocks it made.
        self.gold_blocked_users: Set[str] = set()
        #: Set by :meth:`unblock`: when an admin last lifted this user's block.
        #: Only results recorded after it count toward a new block. A time,
        #: not a list position or a count: re-answering an item replaces its
        #: result and moves it to the end of the list, which shifted a
        #: positional window, and a re-answered check could drive a count
        #: below what had been forgiven.
        self.unblocked_at: Dict[str, datetime] = {}

        # Pre-annotation data (stored per-item)
        self.pre_annotations: Dict[str, Dict[str, Any]] = {}  # item_id -> pre_annotation_data

        # Auto-promotion tracking
        self.item_annotations: Dict[str, Dict[str, Any]] = defaultdict(dict)  # item_id -> {user_id -> response}
        self.promoted_gold_items: List[Dict] = []  # Items promoted to gold via consensus
        self.promoted_gold_labels: Dict[str, Dict[str, Any]] = {}  # Promoted item_id -> consensus_label

        #: item_id -> predictions, from `pre_annotation.predictions_file`.
        #: Kept apart from `pre_annotations`, which caches whatever was found
        #: on the item itself.
        self.file_pre_annotations: Dict[str, Dict[str, Any]] = {}

        # Load data files if configured
        self._load_attention_checks()
        self._load_gold_standards()
        self._load_prediction_file()

        # Restore results recorded by earlier runs of this study.
        self._load_results()

        self.logger.info(f"QualityControlManager initialized: "
                        f"attention_checks={self.qc_config.attention_checks_enabled}, "
                        f"gold_standards={self.qc_config.gold_standards_enabled}, "
                        f"pre_annotation={self.qc_config.pre_annotation_enabled}")

    # ------------------------------------------------------------------
    # Persistence
    #
    # Attention-check and gold results used to live only in this object. A
    # restart for a deploy, a crash or a config change wiped every quality
    # signal the study had collected, and the admin API answered with a clean
    # zero and `enabled: true` -- which reads as "nobody has failed a check"
    # rather than "the record is gone". `is_user_blocked` reads the same list,
    # so a restart also unblocked everyone who had been blocked.
    # ------------------------------------------------------------------

    def _results_file(self) -> Optional[Path]:
        """Where this study's recorded QC results are kept, or None."""
        output_dir = self.config.get("output_annotation_dir")
        if not output_dir:
            return None
        path = Path(output_dir)
        if not path.is_absolute():
            path = Path(self.base_dir) / path
        return path / "quality_control_results.json"

    def _save_results(self) -> None:
        """Write the recorded attention and gold results to disk.

        Best-effort: a study must not stop taking annotations because the
        quality-control side file could not be written.
        """
        path = self._results_file()
        if path is None:
            return

        with self._lock:
            payload = {
                "version": 1,
                "attention_results": {
                    user_id: [self._attention_result_to_dict(r) for r in results]
                    for user_id, results in self.attention_results.items()
                },
                "gold_results": {
                    user_id: [self._gold_result_to_dict(r) for r in results]
                    for user_id, results in self.gold_results.items()
                },
                "items_since_attention": dict(self.user_items_since_attention),
                "items_since_gold": dict(self.user_items_since_gold),
                "counted_items": {u: sorted(items)
                                  for u, items in self.user_counted_items.items()},
                # Auto-promotion state. Empty unless gold_standards.auto_promote
                # is on, but without it a restart un-golds every item the study
                # had promoted and throws away the partial agreement behind the
                # ones still pending.
                "item_annotations": {
                    item_id: dict(by_user)
                    for item_id, by_user in self.item_annotations.items()
                },
                "promoted_gold_items": list(self.promoted_gold_items),
                "promoted_gold_labels": dict(self.promoted_gold_labels),
                "blocked_users": sorted(self.blocked_users),
                "gold_blocked_users": sorted(self.gold_blocked_users),
                "unblocked_at": {u: t.isoformat() for u, t in self.unblocked_at.items()},
            }

        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            tmp.replace(path)
        except OSError as e:
            self.logger.warning("Could not save quality control results to %s: %s", path, e)

    def _load_results(self) -> None:
        """Restore attention and gold results recorded by an earlier run."""
        path = self._results_file()
        if path is None or not path.exists():
            return

        try:
            with open(path, "r", encoding="utf-8") as f:
                payload = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            self.logger.warning("Could not read quality control results from %s: %s", path, e)
            return

        if not isinstance(payload, dict):
            self.logger.warning("Ignoring malformed quality control results in %s", path)
            return

        attention_loaded = gold_loaded = 0
        with self._lock:
            for user_id, records in (payload.get("attention_results") or {}).items():
                for record in records or []:
                    result = self._attention_result_from_dict(user_id, record)
                    if result is not None:
                        self.attention_results[user_id].append(result)
                        attention_loaded += 1

            for user_id, records in (payload.get("gold_results") or {}).items():
                for record in records or []:
                    result = self._gold_result_from_dict(user_id, record)
                    if result is not None:
                        self.gold_results[user_id].append(result)
                        gold_loaded += 1

            for user_id, count in (payload.get("items_since_attention") or {}).items():
                try:
                    self.user_items_since_attention[user_id] = int(count)
                except (TypeError, ValueError):
                    continue
            for user_id, count in (payload.get("items_since_gold") or {}).items():
                try:
                    self.user_items_since_gold[user_id] = int(count)
                except (TypeError, ValueError):
                    continue

            for user_id, items in (payload.get("counted_items") or {}).items():
                if isinstance(items, list):
                    self.user_counted_items[user_id].update(str(i) for i in items)

            for item_id, by_user in (payload.get("item_annotations") or {}).items():
                if isinstance(by_user, dict):
                    self.item_annotations[item_id].update(by_user)

            for gold_item in (payload.get("promoted_gold_items") or []):
                if isinstance(gold_item, dict) and gold_item.get("id") \
                        and gold_item.get("id") != "__phase_page__":
                    self.promoted_gold_items.append(gold_item)

            self.blocked_users.update(str(u) for u in payload.get("blocked_users") or [])
            for user_id, when in (payload.get("unblocked_at") or {}).items():
                try:
                    self.unblocked_at[str(user_id)] = _naive_local(
                        datetime.fromisoformat(str(when).replace("Z", "+00:00")))
                except ValueError:
                    continue
            self.gold_blocked_users.update(
                str(u) for u in payload.get("gold_blocked_users") or [])

            for item_id, label in (payload.get("promoted_gold_labels") or {}).items():
                # Earlier runs promoted consent and survey pages, which share
                # this sentinel id. They are not items.
                if item_id == "__phase_page__":
                    continue
                if isinstance(label, dict):
                    self.promoted_gold_labels[item_id] = label
                    # is_gold_standard() reads gold_labels, so a promoted item
                    # only stays gold if it is restored there too.
                    self.gold_labels.setdefault(item_id, label)

        if attention_loaded or gold_loaded:
            self.logger.info(
                "Restored quality control results: %d attention check(s), "
                "%d gold evaluation(s)", attention_loaded, gold_loaded,
            )

    @staticmethod
    def _attention_result_to_dict(result: "AttentionCheckResult") -> Dict[str, Any]:
        return {
            "item_id": result.item_id,
            "passed": result.passed,
            "expected": result.expected,
            "actual": result.actual,
            "timestamp": result.timestamp.isoformat() if result.timestamp else None,
            "response_time_seconds": result.response_time_seconds,
            "too_fast": result.too_fast,
            "notified": result.notified,
        }

    @staticmethod
    def _gold_result_to_dict(result: "GoldStandardResult") -> Dict[str, Any]:
        return {
            "item_id": result.item_id,
            "correct": result.correct,
            "gold_label": result.gold_label,
            "user_response": result.user_response,
            "explanation": result.explanation,
            "timestamp": result.timestamp.isoformat() if result.timestamp else None,
        }

    @staticmethod
    def _parse_timestamp(value: Any) -> datetime:
        """A stored timestamp as a naive local time.

        A missing or unreadable one is the earliest possible time, not now:
        "now" made a result from before an unblock count as one after it on
        every restart. An offset-aware one (a hand-edited file) is converted,
        so it compares with the naive times Potato writes.
        """
        if isinstance(value, str):
            try:
                return _naive_local(datetime.fromisoformat(value.replace("Z", "+00:00")))
            except ValueError:
                pass
        return datetime.min

    def _attention_result_from_dict(
        self, user_id: str, record: Any
    ) -> Optional["AttentionCheckResult"]:
        if not isinstance(record, dict) or not record.get("item_id"):
            return None
        return AttentionCheckResult(
            item_id=record["item_id"],
            user_id=user_id,
            passed=bool(record.get("passed")),
            expected=record.get("expected") or {},
            actual=record.get("actual") or {},
            timestamp=self._parse_timestamp(record.get("timestamp")),
            response_time_seconds=record.get("response_time_seconds"),
            too_fast=bool(record.get("too_fast")),
            notified=bool(record.get("notified")),
        )

    def _gold_result_from_dict(
        self, user_id: str, record: Any
    ) -> Optional["GoldStandardResult"]:
        if not isinstance(record, dict) or not record.get("item_id"):
            return None
        return GoldStandardResult(
            item_id=record["item_id"],
            user_id=user_id,
            correct=bool(record.get("correct")),
            gold_label=record.get("gold_label") or {},
            user_response=record.get("user_response") or {},
            explanation=record.get("explanation"),
            timestamp=self._parse_timestamp(record.get("timestamp")),
        )

    #: How many serve stamps to keep. One per (annotator, item) currently on
    #: screen is all that is ever needed; the bound is only so a long-running
    #: server does not accumulate one per item ever served.
    _SERVED_AT_LIMIT = 4096

    def record_item_served(self, user_id: str, instance_id: str) -> None:
        """Stamp the moment the server handed this item to this annotator.

        `min_response_time` exists to catch someone clicking through without
        reading. It was checked against `response_time_seconds` from the
        request body -- a number supplied by the annotator's own client, which
        is to say by the only party with a motive to change it. Two annotators
        answering identically, milliseconds apart in a scripted loop, got
        opposite outcomes purely from the number they reported: the one
        claiming 0.4s was blocked, the one claiming 600s passed.

        It also failed open. A client that sent nothing left the value None,
        and the check requires non-None, so it silently did not run at all.

        The server serves the item and receives the save, so it has both ends
        and never has to ask. Monotonic rather than wall-clock: a clock
        adjustment mid-annotation must not read as a fast answer.
        """
        with self._lock:
            key = (user_id, instance_id)
            self._served_at.pop(key, None)
            self._served_at[key] = time.monotonic()
            while len(self._served_at) > self._SERVED_AT_LIMIT:
                self._served_at.popitem(last=False)

    def measured_response_time(self, user_id: str,
                               instance_id: str) -> Optional[float]:
        """Seconds since the server served the item, or None if it cannot say.

        None means the item was not served by this process -- a restart between
        serve and save. The caller says so rather than treating it as a pass;
        an unmeasurable check is not a passed one.

        The stamp is NOT cleared on read. The annotation page saves twice for
        one click, and both saves have to resolve against the same serve.
        """
        with self._lock:
            served = self._served_at.get((user_id, instance_id))
        if served is None:
            return None
        return max(0.0, time.monotonic() - served)

    def _parse_config(self, config: Dict[str, Any]) -> QualityControlConfig:
        """Parse quality control configuration from the main config."""
        qc = QualityControlConfig()

        # Parse attention checks config
        attn_config = config.get('attention_checks', {})
        if attn_config.get('enabled', False):
            qc.attention_checks_enabled = True
            qc.attention_items_file = attn_config.get('items_file')
            qc.attention_frequency = attn_config.get('frequency')
            qc.attention_probability = attn_config.get('probability')
            qc.attention_min_response_time = attn_config.get('min_response_time', 0.0)

            failure_handling = attn_config.get('failure_handling', {})
            qc.attention_warn_threshold = failure_handling.get('warn_threshold', 2)
            qc.attention_warn_message = failure_handling.get('warn_message', qc.attention_warn_message)
            qc.attention_block_threshold = failure_handling.get('block_threshold', 5)
            qc.attention_block_message = failure_handling.get('block_message', qc.attention_block_message)

        # Parse gold standards config
        gold_config = config.get('gold_standards', {})
        if gold_config.get('enabled', False):
            qc.gold_standards_enabled = True
            qc.gold_items_file = gold_config.get('items_file')
            qc.gold_mode = gold_config.get('mode', 'mixed')
            qc.gold_frequency = gold_config.get('frequency')

            accuracy_config = gold_config.get('accuracy', {})
            qc.gold_min_accuracy = accuracy_config.get('min_threshold', 0.7)
            qc.gold_evaluation_count = accuracy_config.get('evaluation_count', 10)
            qc.gold_on_below_threshold = accuracy_config.get('on_below_threshold', 'flag')
            qc.gold_block_message = accuracy_config.get('block_message', qc.gold_block_message)

            feedback_config = gold_config.get('feedback', {})
            qc.gold_show_correct_answer = feedback_config.get('show_correct_answer', False)
            qc.gold_show_explanation = feedback_config.get('show_explanation', False)

            # Auto-promotion settings
            auto_promote = gold_config.get('auto_promote', {})
            if auto_promote.get('enabled', False):
                qc.gold_auto_promote_enabled = True
                qc.gold_auto_promote_min_annotators = auto_promote.get('min_annotators', 3)
                qc.gold_auto_promote_agreement = auto_promote.get('agreement_threshold', 1.0)

        # Drawn-answer tolerance. Read from either block (and from the top level)
        # so a project that only uses attention checks does not have to declare a
        # gold_standards section just to loosen the IoU.
        for source in (config.get('quality_control', {}) or {},
                       gold_config, attn_config):
            if isinstance(source, dict) and 'geometry_iou_tolerance' in source:
                try:
                    qc.geometry_iou_tolerance = float(source['geometry_iou_tolerance'])
                except (TypeError, ValueError):
                    self.logger.warning(
                        "Ignoring non-numeric geometry_iou_tolerance: %r",
                        source['geometry_iou_tolerance'])
                break

        # Parse pre-annotation config
        pre_config = config.get('pre_annotation', {})
        writeback = writeback_prelabel_settings(config)
        if writeback and not pre_config.get('enabled', False):
            # Model-training write-back puts prelabels in item data; without
            # this they were stored and never shown unless the deprecated
            # pre_annotation block was also set, with a matching field.
            qc.pre_annotation_enabled = True
            qc.pre_annotation_field = writeback.get('field', 'predictions')
        elif pre_config.get('enabled', False):
            qc.pre_annotation_enabled = True
            qc.pre_annotation_field = pre_config.get('field', 'predictions')
            qc.pre_annotation_predictions_file = pre_config.get('predictions_file')
            qc.pre_annotation_allow_modification = pre_config.get('allow_modification', True) is not False
            qc.pre_annotation_show_confidence = pre_config.get('show_confidence', False) is True
            threshold = pre_config.get('highlight_low_confidence')
            # A number turns the highlight on; unset, null or false leaves it
            # off. (The config check refuses `true` and out-of-range values.)
            if isinstance(threshold, (int, float)) and not isinstance(threshold, bool):
                qc.pre_annotation_highlight_threshold = float(threshold)
            if not qc.pre_annotation_allow_modification:
                unlocked = sorted(
                    f"{s.get('name')} ({s.get('annotation_type')})"
                    for s in config.get('annotation_schemes') or []
                    if isinstance(s, dict)
                    and s.get('annotation_type') not in LOCKABLE_PRE_ANNOTATION_TYPES)
                if unlocked:
                    self.logger.warning(
                        "pre_annotation.allow_modification: false locks pre-filled "
                        "answers of radio, multiselect, text, likert, slider and "
                        "number schemes only; these stay editable: %s",
                        ", ".join(unlocked))

        return qc

    def _load_json_or_jsonl(self, file_path: str) -> List[Dict[str, Any]]:
        """Load items from a JSON array or JSONL file."""
        with open(file_path, 'r', encoding='utf-8') as f:
            raw = f.read()

        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return parsed
        except json.JSONDecodeError:
            pass

        items = []
        for line_no, line in enumerate(raw.splitlines()):
            line = line.strip()
            if not line:
                continue
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise ValueError(
                    f"Invalid JSON at line {line_no + 1} in {file_path}: {e}"
                ) from e

        return items

    def _load_attention_checks(self) -> None:
        """Load attention check items from file."""
        if not self.qc_config.attention_checks_enabled:
            return

        if not self.qc_config.attention_items_file:
            self.logger.warning("Attention checks enabled but no items_file specified")
            return

        file_path = Path(self.base_dir) / self.qc_config.attention_items_file
        if not file_path.exists():
            self.logger.warning(f"Attention checks file not found: {file_path}")
            return

        try:
            items = self._load_json_or_jsonl(str(file_path))

            for item in items:
                missing = [f for f in ("id", "expected_answer") if f not in item]
                if missing:
                    self.logger.warning(
                        "Attention check item skipped, missing %s: %s",
                        ", ".join(missing), item)
                    continue

                self.attention_items.append(item)
                self.attention_expected[item['id']] = item['expected_answer']

            self.logger.info(f"Loaded {len(self.attention_items)} attention check items")
            self._warn_if_nothing_loaded(
                "Attention checks", self.attention_items, file_path,
                ("id", "expected_answer"))

        except (json.JSONDecodeError, ValueError) as e:
            self.logger.error(f"Failed to parse attention checks file: {e}")
        except Exception as e:
            self.logger.error(f"Failed to load attention checks: {e}")

    def _warn_if_nothing_loaded(self, feature, loaded, file_path, required) -> None:
        """Say loudly when a quality-control feature is on but has no items.

        The per-item warnings scroll past, the manager still reports the
        feature as enabled, and a study can run for weeks with quality control
        doing nothing at all. That is a data-integrity failure, not a
        formatting problem, so it gets ERROR and states the consequence.
        """
        if loaded:
            return
        self.logger.error(
            "%s are enabled but NOT RUNNING: no usable items were loaded from "
            "%s. Every item there was skipped or the file is empty. Each item "
            "needs %s. Until this is fixed, the feature is off and nothing "
            "downstream will say so.",
            feature, file_path, " and ".join(f"`{f}`" for f in required))

    def _load_gold_standards(self) -> None:
        """Load gold standard items from file."""
        if not self.qc_config.gold_standards_enabled:
            return

        if not self.qc_config.gold_items_file:
            self.logger.warning("Gold standards enabled but no items_file specified")
            return

        file_path = Path(self.base_dir) / self.qc_config.gold_items_file
        if not file_path.exists():
            self.logger.warning(f"Gold standards file not found: {file_path}")
            return

        try:
            items = self._load_json_or_jsonl(str(file_path))

            for item in items:
                missing = [f for f in ("id", "gold_label") if f not in item]
                if missing:
                    self.logger.warning(
                        "Gold standard item skipped, missing %s: %s",
                        ", ".join(missing), item)
                    continue

                self.gold_items.append(item)
                self.gold_labels[item['id']] = item['gold_label']
                if 'explanation' in item:
                    self.gold_explanations[item['id']] = item['explanation']

            self.logger.info(f"Loaded {len(self.gold_items)} gold standard items")
            self._warn_if_nothing_loaded(
                "Gold standards", self.gold_items, file_path, ("id", "gold_label"))
            self._warn_about_gold_mode()

        except (json.JSONDecodeError, ValueError) as e:
            self.logger.error(f"Failed to parse gold standards file: {e}")
        except Exception as e:
            self.logger.error(f"Failed to load gold standards: {e}")

    # =========================================================================
    # Attention Check Methods
    # =========================================================================

    def is_attention_check(self, item_id: str) -> bool:
        """Check if an item is an attention check."""
        return item_id in self.attention_expected

    def should_inject_attention_check(self, user_id: str) -> bool:
        """
        Determine if an attention check should be injected for this user.

        Args:
            user_id: The user ID

        Returns:
            True if an attention check should be injected
        """
        if not self.qc_config.attention_checks_enabled or not self.attention_items:
            return False

        with self._lock:
            # Frequency-based injection
            if self.qc_config.attention_frequency:
                items_since = self.user_items_since_attention.get(user_id, 0)
                return items_since >= self.qc_config.attention_frequency

            # Probability-based injection
            if self.qc_config.attention_probability:
                return random.random() < self.qc_config.attention_probability

        return False

    def get_attention_check_item(self, user_id: str, exclude=None) -> Optional[Dict]:
        """
        Get a random attention check item for a user.

        Args:
            user_id: The user ID
            exclude: Item ids that cannot be given, such as checks already in
                the user's queue. Picking one of those used to reset the
                counter and then be refused, so the check was lost and the
                next one was N items away.

        Returns:
            An attention check item dict, or None if none available
        """
        if not self.attention_items:
            return None
        exclude = set(exclude or ())

        with self._lock:
            # Get items this user hasn't seen yet
            seen_ids = {r.item_id for r in self.attention_results.get(user_id, [])}
            available = [item for item in self.attention_items
                         if item['id'] not in seen_ids and item['id'] not in exclude]

            if not available:
                # Recycle answered items, but never one already queued
                available = [item for item in self.attention_items if item['id'] not in exclude]
            if not available:
                return None

            selected = random.choice(available)
            # Reset counter
            self.user_items_since_attention[user_id] = 0
            return selected

    def record_regular_item(self, user_id: str, item_id: Optional[str] = None) -> None:
        """Record that a user annotated a regular (non-attention-check) item.

        Counted once per item when ``item_id`` is given. This runs on every
        save, and with two saves per item ``frequency: N`` fired about every
        N/2 items.
        """
        with self._lock:
            if item_id is not None:
                if item_id in self.user_counted_items[user_id]:
                    return
                self.user_counted_items[user_id].add(item_id)
            self.user_items_since_attention[user_id] = self.user_items_since_attention.get(user_id, 0) + 1
            self.user_items_since_gold[user_id] = self.user_items_since_gold.get(user_id, 0) + 1
        self._save_results()

    def validate_attention_response(
        self,
        user_id: str,
        item_id: str,
        response: Dict[str, Any],
        response_time_seconds: Optional[float] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Validate a response to an attention check.

        Args:
            user_id: The user ID
            item_id: The attention check item ID
            response: The user's response (schema_name -> value)
            response_time_seconds: Time taken to respond

        Returns:
            Dict with validation result if this is an attention check, None otherwise.
            Result includes: passed, warning (optional), blocked (optional), message (optional)
        """
        if item_id not in self.attention_expected:
            return None

        expected = self.attention_expected[item_id]
        answer_ok = self._compare_responses(expected, response)

        # A response faster than min_response_time fails the check, which is what
        # the key is documented to do. It used to only log, and the log line
        # could not fire either, because the response time never reached here.
        too_fast = False
        if (response_time_seconds is not None and
            self.qc_config.attention_min_response_time > 0 and
            response_time_seconds < self.qc_config.attention_min_response_time):
            too_fast = True
            self.logger.warning(f"User {user_id} responded to attention check {item_id} "
                              f"in {response_time_seconds:.1f}s (min: {self.qc_config.attention_min_response_time}s)")

        with self._lock:
            user_results = self.attention_results[user_id]
            previous_failures = self._counted_failures(user_id, user_results)

            # At most one result per (user, item) pair, merged rather than
            # replaced. The annotation page saves twice for one click -- on
            # selection, then again on Next -- and the second save carries the
            # seconds spent looking at the confirmed answer. Keeping the last
            # result therefore erased every min_response_time violation in the
            # ordinary flow: a check answered in 3.9s against a minimum of 8
            # was rewritten as a 40.9s pass by a Next that changed nothing, and
            # the violation survived only as a log line.
            #
            # A re-save may correct the ANSWER. It may not launder the TIMING,
            # so `too_fast` is sticky and the recorded time is the fastest one
            # seen -- that is the reading min_response_time is about.
            prior = next((r for r in user_results if r.item_id == item_id), None)
            if prior is not None:
                too_fast = too_fast or prior.too_fast
                if prior.response_time_seconds is not None:
                    response_time_seconds = (
                        prior.response_time_seconds
                        if response_time_seconds is None
                        else min(response_time_seconds,
                                 prior.response_time_seconds))

            # Once the participant has been told a check failed, the failure
            # stands. Re-answering after the warning is not evidence of
            # attention, and letting it count turned a block back off. A
            # change of answer before any verdict was shown (a misclick
            # corrected on the same page) still counts.
            failed_and_told = prior is not None and not prior.passed and prior.notified
            passed = answer_ok and not too_fast and not failed_and_told
            result = AttentionCheckResult(
                item_id=item_id,
                user_id=user_id,
                passed=passed,
                expected=expected,
                actual=response,
                response_time_seconds=response_time_seconds,
                too_fast=too_fast
            )
            # A failure that stood when an admin lifted the block stays
            # forgiven when the same check is saved again: it keeps the time
            # it was first recorded, before the unblock.
            since = self.unblocked_at.get(user_id)
            if failed_and_told and since is not None and prior.timestamp is not None \
                    and prior.timestamp <= since:
                result.timestamp = prior.timestamp

            self.attention_results[user_id] = [
                r for r in user_results if r.item_id != item_id
            ]
            self.attention_results[user_id].append(result)

            failures = self._counted_failures(user_id, self.attention_results[user_id])

        self._save_results()

        # Check thresholds — only log when crossing for the first time
        response_data = {"passed": passed}

        if failures >= self.qc_config.attention_block_threshold:
            with self._lock:
                self.blocked_users.add(user_id)
                result.notified = True
            self._save_results()
            response_data["blocked"] = True
            # Only the check that crosses the threshold blocks the annotator;
            # later ones find them blocked already (one webhook per block).
            response_data["newly_blocked"] = (
                previous_failures < self.qc_config.attention_block_threshold)
            response_data["message"] = self.qc_config.attention_block_message
            if previous_failures < self.qc_config.attention_block_threshold:
                self.logger.warning(f"User {user_id} blocked after {failures} attention check failures")
        elif failures >= self.qc_config.attention_warn_threshold and not passed:
            with self._lock:
                result.notified = True
            self._save_results()
            response_data["warning"] = True
            response_data["message"] = self.qc_config.attention_warn_message
            if previous_failures < self.qc_config.attention_warn_threshold:
                self.logger.info(f"User {user_id} warned after {failures} attention check failures")

        return response_data

    def is_user_blocked(self, user_id: str) -> bool:
        """True when the user has failed enough attention checks to be blocked.

        Used by the completion flow to serve a failure/screen-out completion
        code instead of the success code.
        """
        if self.is_gold_blocked(user_id):
            return True
        # A recorded block stands whatever the config says now. The block
        # already ended the user's task and gave their items to others;
        # turning the check off afterwards changed nothing about that except
        # their completion code, which flipped to success.
        with self._lock:
            if user_id in self.blocked_users:
                return True
        if not self.qc_config.attention_checks_enabled:
            return False
        with self._lock:
            failures = self._counted_failures(user_id, self.attention_results.get(user_id, []))
        return failures >= self.qc_config.attention_block_threshold

    def _since_unblock(self, user_id: str, results) -> list:
        """The results recorded after an admin last lifted this user's block
        (all of them if no block was ever lifted)."""
        since = self.unblocked_at.get(user_id)
        if since is None:
            return list(results)
        since = _naive_local(since)
        return [r for r in results
                if r.timestamp is not None and _naive_local(r.timestamp) > since]

    def _counted_failures(self, user_id: str, results) -> int:
        """Failed attention checks that count toward the threshold: those
        recorded since the last unblock."""
        return len([r for r in self._since_unblock(user_id, results) if not r.passed])

    def _below_since_unblock(self, user_id: str) -> bool:
        """Gold accuracy under `min_threshold` over the results recorded
        since the last unblock, once there are `evaluation_count` of them.

        The whole history still feeds the reports and the flag list; only the
        decision to block starts again, or a lifted block would come straight
        back at the next gold item.
        """
        with self._lock:
            results = self._since_unblock(user_id, self.gold_results.get(user_id, []))
            correct = len([r for r in results if r.correct])
        if len(results) < self.qc_config.gold_evaluation_count:
            return False
        return correct / len(results) < self.qc_config.gold_min_accuracy

    def unblock(self, user_id: str) -> Dict[str, Any]:
        """Lift this user's attention and gold blocks.

        For an admin who finds a block was wrong -- most often a gold item
        with the wrong label, which stops every annotator who answered it
        correctly. Recorded results are kept; failures so far stop counting
        toward the attention threshold, and the gold accuracy that decides a
        block is measured again from here. Returns what was lifted.
        """
        with self._lock:
            lifted = []
            if user_id in self.blocked_users or (
                    self.qc_config.attention_checks_enabled
                    and self._counted_failures(user_id, self.attention_results.get(user_id, []))
                    >= self.qc_config.attention_block_threshold):
                lifted.append("attention_checks")
            if user_id in self.gold_blocked_users:
                lifted.append("gold_standards")
            self.blocked_users.discard(user_id)
            self.gold_blocked_users.discard(user_id)
            if lifted:
                self.unblocked_at[user_id] = datetime.now()
        if lifted:
            self.logger.warning("Admin lifted the %s block on %s", " and ".join(lifted), user_id)
        self._save_results()
        return {"user_id": user_id, "lifted": lifted}

    def block_message(self, user_id: str) -> str:
        """The message for whichever check blocked this user.

        Pages shown after the block (a reload, the end of the task) used the
        attention-check message for everyone, so an annotator stopped by gold
        accuracy on a study with no attention checks was told they had failed
        attention checks.
        """
        # An empty configured message would leave the page to say "An
        # unexpected error occurred. Please try again." to someone who
        # cannot try again.
        if self.is_gold_blocked(user_id):
            return (self.qc_config.gold_block_message or "").strip() \
                or QualityControlConfig.gold_block_message
        return (self.qc_config.attention_block_message or "").strip() \
            or QualityControlConfig.attention_block_message

    def is_gold_blocked(self, user_id: str) -> bool:
        """True when gold accuracy under `min_threshold` stopped this user.

        A recorded block stands after the config changes. Switching back to
        `on_below_threshold: flag` stops new blocks; it does not reopen the
        task of someone already stopped, whose items went to others, and it
        must not turn their failure code into a success code.
        """
        with self._lock:
            return user_id in self.gold_blocked_users

    def record_skipped_attention_check(self, user_id: str, item_id: str) -> Optional[Dict[str, Any]]:
        """Grade an attention check the user moved past without answering.

        Skipping one recorded nothing, so a participant could press Next past
        every check and finish with no failures and the success code. An
        unanswered check is a failed one. Returns the result dict, or None
        when the item is not a check or already has a result.
        """
        if item_id not in self.attention_expected:
            return None
        with self._lock:
            if any(r.item_id == item_id for r in self.attention_results.get(user_id, [])):
                return None
        return self.validate_attention_response(user_id, item_id, {})

    def get_attention_check_stats(self, user_id: str) -> Dict[str, Any]:
        """Get attention check statistics for a user."""
        with self._lock:
            results = self.attention_results.get(user_id, [])
            passed = len([r for r in results if r.passed])
            failed = len([r for r in results if not r.passed])
            total = passed + failed

            return {
                "total": total,
                "passed": passed,
                "failed": failed,
                "pass_rate": passed / total if total > 0 else 0.0
            }

    # =========================================================================
    # Gold Standard Methods
    # =========================================================================

    def is_gold_standard(self, item_id: str) -> bool:
        """Check if an item is a gold standard."""
        return item_id in self.gold_labels

    def is_configured_gold_standard(self, item_id: str) -> bool:
        """Whether the item came from `items_file` rather than auto-promotion.

        A promoted item is never INJECTED -- it is served as ordinary work and
        graded when it comes up -- so it must still count towards the spacing
        of the checks that are injected. Treating it as a check removed it from
        that counter, and a study promoting aggressively quietly starved its
        own injection frequency.
        """
        return item_id in self.gold_labels and item_id not in self.promoted_gold_labels

    def _warn_about_gold_mode(self) -> None:
        """Say at boot what the configured mode will actually do.

        `mode: training` loads the items, logs the same two lines as a working
        config, passes `validate --strict`, and serves nothing: nothing in the
        codebase delivers gold items during the training phase. The one honest
        signal this subsystem has -- "enabled but NOT RUNNING" -- did not fire
        for the single mode where they are enabled and not running.

        `separate` and `mixed` are the same code path. A config author who
        chose `separate` expecting a dedicated evaluation block gets items
        mixed into the annotation stream, and had no way to find that out.
        """
        if not self.gold_items:
            return
        mode = self.qc_config.gold_mode
        if mode == "training":
            self.logger.warning(
                "gold_standards.mode is 'training': %d gold items are loaded "
                "and NONE will be served. No code path delivers gold items "
                "during the training phase. Use mode: mixed to inject them "
                "into the annotation stream, or the training phase's own "
                "practice questions to grade during training.",
                len(self.gold_items))
        elif mode == "separate":
            self.logger.info(
                "gold_standards.mode 'separate' behaves as 'mixed': %d gold "
                "items are injected into the annotation stream every %s items, "
                "not held back for a dedicated evaluation block.",
                len(self.gold_items), self.qc_config.gold_frequency)

    def should_inject_gold_standard(self, user_id: str, items_since_last: Optional[int] = None) -> bool:
        """
        Determine if a gold standard should be injected.

        Args:
            user_id: The user ID
            items_since_last: Deprecated override; if omitted, uses the gold-specific counter

        Returns:
            True if a gold standard should be injected
        """
        if not self.qc_config.gold_standards_enabled or not self.gold_items:
            return False

        if self.qc_config.gold_mode == 'training':
            return False

        if items_since_last is None:
            items_since_last = self.user_items_since_gold.get(user_id, 0)

        if self.qc_config.gold_frequency:
            return items_since_last >= self.qc_config.gold_frequency

        return False

    def get_gold_standard_item(self, user_id: str, exclude=None) -> Optional[Dict]:
        """
        Get a gold standard item for a user.

        Args:
            user_id: The user ID
            exclude: Item ids that cannot be given (already in the user's
                queue); see get_attention_check_item.

        Returns:
            A gold standard item dict, or None if none available
        """
        if not self.gold_items:
            return None
        exclude = set(exclude or ())

        with self._lock:
            # Get items this user hasn't seen yet
            seen_ids = {r.item_id for r in self.gold_results.get(user_id, [])}
            available = [item for item in self.gold_items
                         if item['id'] not in seen_ids and item['id'] not in exclude]

            if not available:
                # Recycle answered items, but never one already queued
                available = [item for item in self.gold_items if item['id'] not in exclude]
            if not available:
                return None

            self.user_items_since_gold[user_id] = 0
            return random.choice(available)

    def validate_gold_response(
        self,
        user_id: str,
        item_id: str,
        response: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """
        Validate a response against a gold standard.

        By default, gold standards are "silent" - results are recorded for admin
        review but no feedback is shown to users. This can be changed via config
        for training scenarios.

        Args:
            user_id: The user ID
            item_id: The gold standard item ID
            response: The user's response

        Returns:
            Dict with validation result if this is a gold standard, None otherwise.
            By default only contains 'recorded': True to indicate silent recording.
            If feedback is enabled, also includes: correct, gold_label, explanation.
        """
        if item_id not in self.gold_labels:
            return None
        # An auto-promoted item's gold IS its source annotators' consensus,
        # so grading them on it scores them against themselves: two
        # annotators who agreed read 3/3 gold accuracy with no independent
        # gold at all.
        if any(item.get("id") == item_id and user_id in (item.get("source_annotators") or [])
               for item in self.promoted_gold_items):
            return None

        gold = self.gold_labels[item_id]
        correct = self._compare_responses(gold, response)
        explanation = self.gold_explanations.get(item_id)

        # Record result (always happens, regardless of feedback settings)
        result = GoldStandardResult(
            item_id=item_id,
            user_id=user_id,
            correct=correct,
            gold_label=gold,
            user_response=response,
            explanation=explanation
        )

        # Record result — at most one result per (user, item) pair, the same
        # rule attention checks use. Appending unconditionally made the
        # denominator count *saves* rather than gold items: an annotator who
        # changed their mind three times on one gold item was scored 1/3, and
        # one who nudged a slider seven times was scored as having answered
        # seven gold items.
        with self._lock:
            self.gold_results[user_id] = [
                r for r in self.gold_results[user_id] if r.item_id != item_id
            ]
            self.gold_results[user_id].append(result)
        self._save_results()

        # By default, gold standards are silent (recorded but no feedback to user)
        # Only include feedback if explicitly enabled in config
        show_feedback = (self.qc_config.gold_show_correct_answer or
                        self.qc_config.gold_show_explanation)

        # The accuracy threshold is a MEASUREMENT and is evaluated whether or
        # not the annotator is told. It used to sit inside the feedback branch
        # below, so configuring `accuracy.min_threshold` on a silent study --
        # the mode gold standards are recommended for -- evaluated nothing at
        # all, and the admin dashboard had no way to learn who was under it.
        below_threshold = self._note_accuracy_threshold(user_id)

        if self.qc_config.gold_on_below_threshold == "block" and self._below_since_unblock(user_id):
            # Stopping the annotator is not feedback on the item, so it applies
            # to silent studies too; the message names no item and no answer.
            with self._lock:
                newly_blocked = user_id not in self.gold_blocked_users
                self.gold_blocked_users.add(user_id)
            if newly_blocked:
                self._save_results()
                accuracy_data = self.get_gold_accuracy(user_id)
                self.logger.warning(
                    "%s blocked: gold standard accuracy %.2f over %d items is "
                    "under the threshold %.2f", user_id, accuracy_data["accuracy"],
                    accuracy_data["total"], self.qc_config.gold_min_accuracy)
            blocked = {"recorded": True, "blocked": True,
                       "newly_blocked": newly_blocked,
                       "reason": "gold_accuracy",
                       "message": self.qc_config.gold_block_message}
            if show_feedback:
                blocked["correct"] = correct
            return blocked

        if not show_feedback:
            # Silent recording - just indicate it was recorded, no user feedback
            return {"recorded": True, "silent": True}

        # Build response with feedback (only if enabled)
        response_data = {"correct": correct, "recorded": True}

        if self.qc_config.gold_show_correct_answer:
            response_data["gold_label"] = gold

        if self.qc_config.gold_show_explanation and explanation:
            response_data["explanation"] = explanation

        if below_threshold:
            accuracy_data = self.get_gold_accuracy(user_id)
            response_data["accuracy_warning"] = True
            response_data["current_accuracy"] = accuracy_data["accuracy"]
            response_data["required_accuracy"] = self.qc_config.gold_min_accuracy

        return response_data

    def _note_accuracy_threshold(self, user_id: str) -> bool:
        """Whether this annotator is under `accuracy.min_threshold`, logged once.

        Silence is the default for gold standards, and silence towards the
        ANNOTATOR is right. Silence towards the researcher is not: the
        threshold exists to tell them who to look at.
        """
        accuracy_data = self.get_gold_accuracy(user_id)
        if accuracy_data["total"] < self.qc_config.gold_evaluation_count:
            return False
        if accuracy_data["accuracy"] >= self.qc_config.gold_min_accuracy:
            self._gold_below_threshold.discard(user_id)
            return False
        if user_id not in self._gold_below_threshold:
            self._gold_below_threshold.add(user_id)
            self.logger.warning(
                "%s is below the gold standard accuracy threshold: %.2f over "
                "%d evaluated items, threshold %.2f",
                user_id, accuracy_data["accuracy"], accuracy_data["total"],
                self.qc_config.gold_min_accuracy)
        return True

    def users_below_accuracy_threshold(self) -> List[str]:
        """Annotators under `accuracy.min_threshold`, recomputed from results."""
        if not self.qc_config.gold_standards_enabled:
            return []
        under = []
        for user_id in list(self.gold_results.keys()):
            accuracy_data = self.get_gold_accuracy(user_id)
            if (accuracy_data["total"] >= self.qc_config.gold_evaluation_count
                    and accuracy_data["accuracy"] < self.qc_config.gold_min_accuracy):
                under.append(user_id)
        return sorted(under)

    def get_gold_accuracy(self, user_id: str) -> Dict[str, Any]:
        """Get gold standard accuracy for a user."""
        with self._lock:
            results = self.gold_results.get(user_id, [])
            correct = len([r for r in results if r.correct])
            total = len(results)

            return {
                "total": total,
                "correct": correct,
                "accuracy": correct / total if total > 0 else 0.0,
                "results": [
                    {
                        "item_id": r.item_id,
                        "correct": r.correct,
                        "timestamp": r.timestamp.isoformat()
                    }
                    for r in results
                ]
            }

    # =========================================================================
    # Gold Standard Auto-Promotion Methods
    # =========================================================================

    def record_item_annotation(
        self,
        item_id: str,
        user_id: str,
        response: Dict[str, Any],
        origin: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Record an annotation for potential gold standard auto-promotion.

        When enough annotators agree on a label, the item is automatically
        promoted to the gold standard pool.

        A declared machine rater's answer is not recorded. Gold is what later
        annotators are graded against, and tools that share a reference
        database make the same mistake together, so their agreement is
        correlated error rather than evidence. Counting them would let three
        pipelines promote their shared error to the answer key with no person
        involved. People who agree with the tools still promote the item on
        their own.

        Args:
            item_id: The item ID
            user_id: The user ID
            response: The user's annotation response
            origin: The participant's origin (``user_state.origin``). None or
                empty means a person, as everywhere else.

        Returns:
            Dict with promotion info if item was promoted, None otherwise
        """
        if not self.qc_config.gold_auto_promote_enabled:
            return None

        from potato.annotator_origin import is_machine
        if is_machine(origin):
            return None

        # Don't track items that are already gold standards
        if self.is_gold_standard(item_id):
            return None

        with self._lock:
            # Record the ANSWER, not the wire payload. A payload carries the
            # same selection twice -- {"stance": "on", "stance:Sincere": "on"}
            # -- and grouping by wire key made the "stance": "on" half agree
            # between two annotators who had answered OPPOSITELY. The item was
            # then promoted as unanimous with a consensus label asserting both
            # answers, and everyone graded against it afterwards was wrong.
            self.item_annotations[item_id][user_id] = canonical_wire_answer(response)

            # Check if we have enough annotators
            annotations = self.item_annotations[item_id]
            if len(annotations) < self.qc_config.gold_auto_promote_min_annotators:
                promotion_result = None
            else:
                # Check agreement
                promotion_result = self._check_and_promote(item_id, annotations)

        self._save_results()
        return promotion_result

    def _check_and_promote(
        self,
        item_id: str,
        annotations: Dict[str, Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        """
        Check if annotations meet agreement threshold and promote if so.

        Args:
            item_id: The item ID
            annotations: Dict of user_id -> response

        Returns:
            Promotion info if promoted, None otherwise
        """
        # Extract responses and check agreement for each schema
        consensus_label = {}
        all_schemas_agree = True

        # Group by schema
        schema_responses: Dict[str, List[Any]] = defaultdict(list)
        for user_id, response in annotations.items():
            for schema, value in response.items():
                schema_responses[schema].append(value)

        # Check agreement for each schema
        ratios = []
        for schema, values in schema_responses.items():
            # A schema only one annotator answered is not unanimous, it is
            # unopposed. Without this a partially-answered item promotes on a
            # single opinion as soon as any OTHER schema has enough of them.
            if len(values) < self.qc_config.gold_auto_promote_min_annotators:
                all_schemas_agree = False
                break

            # Calculate agreement ratio
            from collections import Counter
            value_counts = Counter(str(v).lower() for v in values)
            ranked = value_counts.most_common(2)
            most_common_value, most_common_count = ranked[0]
            agreement_ratio = most_common_count / len(values)
            ratios.append(agreement_ratio)

            # A tie has no consensus. With agreement_threshold 0.5 a 1-1 split
            # passed ">=" and promoted whichever label was counted first.
            tied = len(ranked) > 1 and ranked[1][1] == most_common_count
            if not tied and agreement_ratio >= self.qc_config.gold_auto_promote_agreement:
                # Find the original value (not lowercased)
                for v in values:
                    if str(v).lower() == most_common_value:
                        consensus_label[schema] = v
                        break
            else:
                all_schemas_agree = False
                break

        if not all_schemas_agree:
            return None

        # Promote to gold standard
        self._promote_to_gold(item_id, consensus_label, annotations)

        self.logger.info(f"Auto-promoted item {item_id} to gold standard with label: {consensus_label}")

        return {
            "promoted": True,
            "item_id": item_id,
            "consensus_label": consensus_label,
            "annotator_count": len(annotations),
            # The weakest schema's majority share; 1.0 only when unanimous.
            "agreement": min(ratios) if ratios else None,
        }

    def _promote_to_gold(
        self,
        item_id: str,
        consensus_label: Dict[str, Any],
        source_annotations: Dict[str, Dict[str, Any]]
    ) -> None:
        """
        Promote an item to the gold standard pool.

        Args:
            item_id: The item ID to promote
            consensus_label: The agreed-upon label
            source_annotations: The annotations that led to promotion
        """
        # Create gold standard entry
        gold_item = {
            "id": item_id,
            "gold_label": consensus_label,
            "auto_promoted": True,
            "promoted_at": datetime.now().isoformat(),
            "source_annotators": list(source_annotations.keys()),
            "annotator_count": len(source_annotations)
        }

        # Add to promoted gold items
        self.promoted_gold_items.append(gold_item)
        self.promoted_gold_labels[item_id] = consensus_label

        # Also add to main gold labels so is_gold_standard() works
        self.gold_labels[item_id] = consensus_label

    def get_promoted_gold_standards(self) -> List[Dict]:
        """Get all items that were auto-promoted to gold standards."""
        with self._lock:
            return list(self.promoted_gold_items)

    def get_promotion_candidates(self) -> List[Dict[str, Any]]:
        """
        Get items that are close to being promoted (for admin visibility).

        Returns items with annotations but not yet meeting the threshold.
        """
        candidates = []

        with self._lock:
            min_annotators = self.qc_config.gold_auto_promote_min_annotators

            for item_id, annotations in self.item_annotations.items():
                if item_id in self.gold_labels:
                    continue  # Already a gold standard

                if len(annotations) == 0:
                    continue

                # Calculate current agreement
                schema_agreement = {}
                schema_responses: Dict[str, List[Any]] = defaultdict(list)

                for user_id, response in annotations.items():
                    for schema, value in response.items():
                        schema_responses[schema].append(value)

                for schema, values in schema_responses.items():
                    from collections import Counter
                    value_counts = Counter(str(v).lower() for v in values)
                    if value_counts:
                        most_common_value, most_common_count = value_counts.most_common(1)[0]
                        schema_agreement[schema] = {
                            "value": most_common_value,
                            "count": most_common_count,
                            "total": len(values),
                            "agreement": most_common_count / len(values)
                        }

                candidates.append({
                    "item_id": item_id,
                    "annotator_count": len(annotations),
                    "needed_annotators": min_annotators,
                    "schema_agreement": schema_agreement
                })

        return candidates

    # =========================================================================
    # Pre-annotation Methods
    # =========================================================================

    def extract_pre_annotations(self, item_id: str, item_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Extract pre-annotation data from an item.

        Args:
            item_id: The item ID
            item_data: The item's data dictionary

        Returns:
            Pre-annotation data dict if available, None otherwise
        """
        if not self.qc_config.pre_annotation_enabled:
            return None

        field = self.qc_config.pre_annotation_field
        if field not in item_data:
            from_file = self.file_pre_annotations.get(str(item_id))
            if from_file:
                self.pre_annotations[item_id] = from_file
                return from_file
            return None

        pre_data = item_data[field]
        if not isinstance(pre_data, dict):
            self.logger.warning(f"Pre-annotation field '{field}' in item {item_id} is not a dict")
            return None

        # Cache for later use
        self.pre_annotations[item_id] = pre_data
        return pre_data

    def _load_prediction_file(self) -> None:
        """Load `pre_annotation.predictions_file`, if one is named.

        The key was accepted by the config, published in the JSON schema, and
        read by nothing. Its sibling `field` works, so an author who set
        `predictions_file`, booted clean and saw no pre-filled answers had no
        reason to suspect the key -- they would suspect their paths, their data
        shape, or the feature. `validate --strict` said "OK".

        It is also the more natural of the two spellings. Every other
        file-shaped key in Potato names a file (`gold_standards.items_file`,
        `attention_checks.items_file`, `data_files`), while the route that
        worked required folding the predictions into every item of the corpus.
        Someone arriving with a model's output file will reach for this one.

        Two shapes are accepted, because both are what a model writes: a
        mapping of item id to predictions, and a list of records each naming
        its own id.
        """
        path_name = self.qc_config.pre_annotation_predictions_file
        if not self.qc_config.pre_annotation_enabled or not path_name:
            return

        path = Path(self.base_dir) / path_name
        if not path.is_file():
            self.logger.warning(
                "pre_annotation.predictions_file %s does not exist; no "
                "pre-annotations will be seeded from a file.", path)
            return

        try:
            if path.suffix.lower() in (".jsonl", ".ndjson"):
                records = self._load_json_or_jsonl(str(path))
            else:
                with open(path, "r", encoding="utf-8") as handle:
                    records = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            self.logger.warning(
                "Could not read pre_annotation.predictions_file %s: %s",
                path, exc)
            return

        field = self.qc_config.pre_annotation_field
        loaded = {}
        if isinstance(records, dict):
            for item_id, predictions in records.items():
                if isinstance(predictions, dict):
                    loaded[str(item_id)] = predictions
        elif isinstance(records, list):
            for record in records:
                if not isinstance(record, dict):
                    continue
                item_id = record.get("id") or record.get("instance_id")
                if item_id is None:
                    continue
                predictions = record.get(field, record.get("predictions"))
                if isinstance(predictions, dict):
                    loaded[str(item_id)] = predictions

        self.file_pre_annotations = loaded
        if loaded:
            self.logger.info(
                "Loaded pre-annotations for %d item(s) from %s",
                len(loaded), path)
        else:
            self.logger.warning(
                "pre_annotation.predictions_file %s held no usable records. "
                "Expected {item_id: {schema: value}} or a list of records each "
                "with an `id` and a %r object.", path, field)

    def get_pre_annotations(self, item_id: str) -> Optional[Dict[str, Any]]:
        """Get cached pre-annotations for an item."""
        return self.pre_annotations.get(item_id)

    def get_pre_annotation_config(self) -> Dict[str, Any]:
        """Get pre-annotation configuration for frontend."""
        if not self.qc_config.pre_annotation_enabled:
            return {"enabled": False}

        return {
            "enabled": True,
            "allow_modification": self.qc_config.pre_annotation_allow_modification,
            "show_confidence": self.qc_config.pre_annotation_show_confidence,
            "highlight_threshold": self.qc_config.pre_annotation_highlight_threshold
        }

    def _schemes_by_name(self) -> Dict[str, Dict[str, Any]]:
        return {s.get("name"): s for s in (self.config.get("annotation_schemes") or [])
                if isinstance(s, dict) and s.get("name")}

    def decorate_pre_annotations(self, soup, pre_annotation_data: Optional[Dict[str, Any]],
                                 stored: Any = None) -> None:
        """Mark the model's pre-filled answers on an annotation page.

        Called on the parsed page after the answers are filled in, on every
        render of the item (not only the first), so the marks and the lock are
        still there when the annotator comes back to it:

        - ``show_confidence``: a text badge with the model's confidence beside
          each pre-filled option (radio, multiselect, likert), or one line
          under the question for other types.
        - ``highlight_low_confidence``: a question whose prediction is below
          the threshold gets the ``pre-annotation-low-confidence`` class (an
          outline) and a line of text saying so.
        - ``allow_modification: false``: the inputs of a question with a
          pre-filled answer of a lockable type are disabled, with a line
          saying why. The server refuses a save that changes the answer
          (:meth:`pre_annotation_lock_refusal`).
        """
        settings = self.qc_config
        if not settings.pre_annotation_enabled or not isinstance(pre_annotation_data, dict):
            return
        show = settings.pre_annotation_show_confidence
        threshold = settings.pre_annotation_highlight_threshold
        lock = not settings.pre_annotation_allow_modification
        if not (show or threshold is not None or lock):
            return
        schemes = self._schemes_by_name()
        item_level = "confidence" not in schemes
        shown = seeds_in_effect(schemes, stored, pre_annotation_data)
        for name, scheme in schemes.items():
            if name not in shown:
                continue
            form = soup.find("form", attrs={"data-schema-name": name})
            if form is None:
                continue
            atype = scheme.get("annotation_type")
            overall, by_label = prediction_confidence(pre_annotation_data, name,
                                                      item_level=item_level)
            seeded = seeded_label_values(scheme, pre_annotation_data[name])
            locked = lock and atype in LOCKABLE_PRE_ANNOTATION_TYPES and bool(seeded)
            low = threshold is not None and overall is not None and overall < threshold
            if not (locked or low or (show and overall is not None)):
                continue

            note_id = f"pre-annotation-note-{_dom_safe(name)}"
            lines: List[str] = []
            badges = 0
            if show and atype in _OPTION_BADGE_TYPES:
                for label_name in seeded:
                    confidence = by_label.get(label_name, overall)
                    if confidence is None:
                        continue
                    if _add_option_badge(soup, form, name, label_name, confidence,
                                         threshold):
                        badges += 1
            if show and overall is not None and not badges:
                lines.append(f"Model confidence: {_percent(overall)}.")
            if low:
                form["class"] = list(form.get("class") or []) + ["pre-annotation-low-confidence"]
                form["data-pre-annotation-confidence"] = f"{overall:.4g}"
                lines.append(
                    f"Low model confidence (below {_percent(threshold)}): check this answer."
                    if show else "Low model confidence: check this answer.")
            if locked:
                form["class"] = list(form.get("class") or []) + ["pre-annotation-locked"]
                form["data-pre-annotation-locked"] = "true"
                for element in form.find_all(["input", "select", "textarea", "button"]):
                    if element.name == "input" and (element.get("type") or "").lower() == "hidden":
                        continue
                    element["disabled"] = "disabled"
                    element["data-pre-annotation-locked"] = "true"
                    element["aria-describedby"] = " ".join(
                        filter(None, [element.get("aria-describedby"), note_id]))
                lines.append("Pre-filled by a model. This study does not allow "
                             "changes to this answer.")
            if not lines:
                continue
            note = soup.new_tag("p", attrs={"class": "pre-annotation-note", "id": note_id})
            for index, line in enumerate(lines):
                if index:
                    note.append(" ")
                span = soup.new_tag("span")
                span.string = line
                note.append(span)
            legend = form.find("legend")
            if legend is not None:
                legend.insert_after(note)
            else:
                form.insert(0, note)

    def locked_pre_annotations(self, username: str, instance_id: str) -> Dict[str, Dict[str, str]]:
        """``{schema: {label: value}}``: the pre-filled answers this annotator
        may not change on this item (``allow_modification: false``).

        Worked out again from the predictions on every call, by the same rule
        that decides what the page shows (``visible_pre_annotations``), so it
        needs nothing stored and a held-out annotator, who was shown no
        prediction, has nothing locked.
        """
        if not self.qc_config.pre_annotation_enabled or self.qc_config.pre_annotation_allow_modification:
            return {}
        if not isinstance(instance_id, str) or not instance_id:
            return {}
        from potato.item_state_management import get_item_state_manager
        ism = get_item_state_manager()
        if ism is None or not ism.has_item(instance_id):
            return {}
        item = ism.get_item(instance_id)
        from potato.flask_server import visible_pre_annotations  # noqa: cross-import
        data, _, _ = visible_pre_annotations(username, instance_id, item)
        if not isinstance(data, dict):
            return {}
        from potato.flask_server import get_annotations_for_user_on  # noqa: cross-import
        try:
            stored = get_annotations_for_user_on(username, instance_id)
        except Exception:  # noqa: BLE001 - no state: the page would pre-fill
            stored = {}
        shown = seeds_in_effect(self._schemes_by_name(), stored, data)
        locked = {}
        for name, scheme in self._schemes_by_name().items():
            if name in shown and scheme.get("annotation_type") in LOCKABLE_PRE_ANNOTATION_TYPES:
                seeded = seeded_label_values(scheme, data[name])
                if seeded:
                    locked[name] = seeded
        return locked

    def pre_annotation_lock_refusal(self, username: str, instance_id: str,
                                    per_schema: Dict[str, Dict[str, Any]],
                                    cleared=(), complete_set: bool = True) -> Optional[str]:
        """The refusal message for a save that changes a locked pre-filled
        answer, or None.

        ``per_schema`` is ``{schema: {label: value}}`` as the save would store
        it. With *complete_set* the incoming labels are the question's whole
        answer and must equal the pre-filled one; otherwise (the legacy
        one-input format) a value that differs, or an empty value for a
        pre-filled label, is a change. A question named in *cleared* is a
        change.
        """
        if not self.qc_config.pre_annotation_enabled or self.qc_config.pre_annotation_allow_modification:
            return None
        cleared = {c for c in (cleared or ()) if isinstance(c, str)}
        touched = set(per_schema or {}) | cleared
        if not touched:
            return None
        locked = self.locked_pre_annotations(username, instance_id)
        for name in sorted(touched & set(locked)):
            expected = locked[name]
            incoming = per_schema.get(name) if isinstance((per_schema or {}).get(name), dict) else {}
            incoming = {str(k): v for k, v in incoming.items()}
            if complete_set:
                filled = {k: v for k, v in incoming.items() if v not in (None, "")}
                changed = (set(filled) != set(expected)
                           or any(not _same_answer(expected[k], filled[k]) for k in filled))
            else:
                changed = name in cleared or any(
                    (k in expected) if v in (None, "") else
                    (k not in expected or not _same_answer(expected[k], v))
                    for k, v in incoming.items())
            if changed:
                self.logger.warning(
                    "Refused a save by %s that changes the pre-filled answer to '%s' on %s "
                    "(pre_annotation.allow_modification is false)", username, name, instance_id)
                return (f"The answer to '{name}' was pre-filled by a model and this "
                        f"study does not allow changes to it.")
        return None

    # =========================================================================
    # Utility Methods
    # =========================================================================

    def _geometry_tolerance(self) -> float:
        """Minimum IoU for a drawn answer to count as matching the gold shape."""
        return getattr(self.qc_config, "geometry_iou_tolerance",
                       DEFAULT_GEOMETRY_TOLERANCE)

    def _compare_responses(self, expected: Dict[str, Any], actual: Dict[str, Any]) -> bool:
        """
        Compare expected and actual responses.

        Handles various response formats:
        - Simple key-value pairs
        - Lists (for multiselect)
        - Nested structures

        Args:
            expected: The expected response
            actual: The actual response

        Returns:
            True if responses match
        """
        for key, expected_value in expected.items():
            readings = self._answer_readings(key, actual)
            if not readings:
                return False
            if not any(self._value_matches(expected_value, reading)
                       for reading in readings):
                return False
        return True

    #: Values a client sends for "this option is selected" where the option
    #: itself is carried by the key. The browser's own default for a checked
    #: radio is "on"; rooms wrote "true" until it was aligned.
    _SELECTED_MARKERS = {"on", "true", "yes", "1", "checked", "selected"}

    def _answer_readings(self, key: str, actual: Dict[str, Any]) -> List[Any]:
        """Every defensible reading of the annotator's answer for one schema.

        ``/updateinstance`` accepts two payload shapes for the same selection,
        and quality control only ever read one of them. The annotation page
        posts ``{"sarcasm:Sarcastic": "Sarcastic"}`` -- the label in both
        halves -- so comparing the value happened to work there. A client that
        posts what the form element actually holds sends
        ``{"sarcasm:Sarcastic": "on"}``, where the answer is in the KEY and the
        value is the DOM default. Potato's own simulator sends that shape, so a
        simulated annotator failed every check it was given no matter what it
        answered, and anyone validating a QC config with the simulator saw 0%
        and no reason for it.

        Returned most-specific first. A reading is a candidate, not a claim:
        the caller passes the check if any one of them matches.
        """
        readings: List[Any] = []
        labelled = any(
            (parsed := split_annotation_key(k)) is not None and parsed[0] == key
            for k in actual)
        # `/updateinstance` also writes the bare schema key, overwritten once
        # per posted option, so for a multiselect it holds whichever box was
        # posted LAST. Offering it as a reading let an annotator who ticked
        # every box pass whenever the expected one happened to be posted last,
        # and fail the same answer posted in another order. When the per-label
        # keys are present they are the answer; the bare key is a lossy copy.
        if key in actual and not labelled:
            readings.append(actual[key])

        # Both separators, because the route accepts both and its own 400
        # message asks callers for the one that used to be misread. Splitting
        # on the first colon turned `stance:::Sincere` into the label
        # "::Sincere", so an annotator following the documented shape scored
        # 0% on every gold item and attention check while storing exactly the
        # same annotation as one who scored 100%.
        selected, values = [], []
        for actual_key, val in actual.items():
            parsed = split_annotation_key(actual_key)
            if parsed is None or parsed[0] != key:
                continue
            values.append(val)
            if self._is_selected(val):
                selected.append(parsed[1])

        if len(values) == 1:
            readings.append(values[0])
        elif values:
            readings.append(values)

        # Multiselect: the labels the annotator ticked, both as a set and --
        # when there is exactly one -- as the bare label, because a single-choice
        # expected answer is written as a string, not a one-element list.
        if selected:
            readings.append(selected)
            if len(selected) == 1:
                readings.append(selected[0])

        return readings

    def _is_selected(self, value: Any) -> bool:
        """Whether a posted value means "this option was chosen"."""
        if value is None or value is False:
            return False
        if isinstance(value, str):
            return value.strip() != "" and value.strip().lower() != "off"
        return bool(value) or value == 0

    def _value_matches(self, expected_value: Any, actual_value: Any) -> bool:
        """One expected answer against one reading of the actual answer."""
        if actual_value is None:
            return False

        # Drawn answers (boxes, polygons, masks, points) are graded by
        # overlap, not equality. Two annotators never produce byte-identical
        # geometry, so string comparison failed EVERY image gold standard and
        # attention check regardless of how well the annotator drew — making
        # both features unusable on vision projects.
        #
        # Checked before the list branch below, because a geometry answer IS
        # a list and would otherwise be set-compared as though the objects
        # were label strings (and unhashable dicts would raise).
        #
        # Shares its comparator with training practice questions
        # (server_utils.training_grading) so a project's gold standards and
        # its training answers are graded to the same standard.
        if looks_like_geometry(expected_value):
            return geometry_answer_is_correct(
                actual_value, expected_value, self._geometry_tolerance())

        # A chemical structure key, graded by structure (same comparator as
        # training answers). Before the dict branch: a key IS a dict.
        from potato.chemistry.structures import answer_is_correct, is_answer_key
        if is_answer_key(expected_value):
            return answer_is_correct(actual_value, expected_value)

        if isinstance(expected_value, list):
            if not isinstance(actual_value, list):
                actual_value = [actual_value]
            try:
                return set(expected_value) == set(actual_value)
            except TypeError:
                # Unhashable members: fall back to an order-insensitive
                # comparison rather than raising out of a grading pass.
                return (len(expected_value) == len(actual_value)
                        and all(e in actual_value for e in expected_value))
        if isinstance(expected_value, dict):
            return (isinstance(actual_value, dict)
                    and self._compare_responses(expected_value, actual_value))
        if isinstance(actual_value, list):
            # A single expected answer against a multi-reading: matches when
            # that is the only thing the annotator chose.
            return (len(actual_value) == 1
                    and self._value_matches(expected_value, actual_value[0]))
        return str(expected_value).lower() == str(actual_value).lower()

    def get_all_attention_results(self) -> Dict[str, List[Dict]]:
        """Get all attention check results for all users."""
        with self._lock:
            return {
                user_id: [
                    {
                        "item_id": r.item_id,
                        "passed": r.passed,
                        "timestamp": r.timestamp.isoformat(),
                        "response_time": r.response_time_seconds,
                        "too_fast": r.too_fast
                    }
                    for r in results
                ]
                for user_id, results in self.attention_results.items()
            }

    def get_all_gold_results(self) -> Dict[str, List[Dict]]:
        """Get all gold standard results for all users."""
        with self._lock:
            return {
                user_id: [
                    {
                        "item_id": r.item_id,
                        "correct": r.correct,
                        "timestamp": r.timestamp.isoformat()
                    }
                    for r in results
                ]
                for user_id, results in self.gold_results.items()
            }

    def get_quality_metrics(self) -> Dict[str, Any]:
        """Get comprehensive quality control metrics for admin dashboard."""
        with self._lock:
            # Attention check metrics
            attention_metrics = {
                "enabled": self.qc_config.attention_checks_enabled,
                "total_items": len(self.attention_items),
                "total_checks": sum(len(r) for r in self.attention_results.values()),
                "total_passed": sum(
                    len([x for x in r if x.passed])
                    for r in self.attention_results.values()
                ),
                "total_failed": sum(
                    len([x for x in r if not x.passed])
                    for r in self.attention_results.values()
                ),
                "by_user": {}
            }

            for user_id, results in self.attention_results.items():
                passed = len([r for r in results if r.passed])
                failed = len([r for r in results if not r.passed])
                attention_metrics["by_user"][user_id] = {
                    "passed": passed,
                    "failed": failed,
                    "pass_rate": passed / (passed + failed) if (passed + failed) > 0 else 0
                }

            # Gold standard metrics
            # `total_items` used to read len(self.gold_items), which counts the
            # configured pool only, while `by_item` below is built from every
            # graded item. A study with auto-promotion on reported 3 total and
            # listed 13.
            gold_metrics = {
                "enabled": self.qc_config.gold_standards_enabled,
                "total_items": len(self.gold_labels),
                "configured_items": len(self.gold_items),
                "promoted_items": len(self.promoted_gold_labels),
                "mode": self.qc_config.gold_mode,
                "below_accuracy_threshold": self.users_below_accuracy_threshold(),
                "on_below_threshold": self.qc_config.gold_on_below_threshold,
                "blocked_users": sorted(self.gold_blocked_users),
                "total_evaluations": sum(len(r) for r in self.gold_results.values()),
                "total_correct": sum(
                    len([x for x in r if x.correct])
                    for r in self.gold_results.values()
                ),
                "total_incorrect": sum(
                    len([x for x in r if not x.correct])
                    for r in self.gold_results.values()
                ),
                "by_user": {},
                "by_item": {}
            }

            for user_id, results in self.gold_results.items():
                correct = len([r for r in results if r.correct])
                total = len(results)
                # Auto-promotion makes the headline denominator depend on when
                # an annotator arrived: items promoted behind them are graded,
                # items promoted ahead of them are not. Three annotators on the
                # same 12 items scored 2/2, 2/2 and 10/10. The configured pool
                # is the same for everyone, so it is the comparable number and
                # it is reported alongside.
                configured = [r for r in results
                              if self.is_configured_gold_standard(r.item_id)]
                configured_correct = len([r for r in configured if r.correct])
                gold_metrics["by_user"][user_id] = {
                    "correct": correct,
                    "total": total,
                    "accuracy": correct / total if total > 0 else 0,
                    "configured_correct": configured_correct,
                    "configured_total": len(configured),
                    "configured_accuracy": (configured_correct / len(configured)
                                            if configured else 0),
                }

            # Per-item accuracy
            item_results = defaultdict(lambda: {"correct": 0, "total": 0})
            for results in self.gold_results.values():
                for r in results:
                    item_results[r.item_id]["total"] += 1
                    if r.correct:
                        item_results[r.item_id]["correct"] += 1

            for item_id, counts in item_results.items():
                gold_metrics["by_item"][item_id] = {
                    "correct": counts["correct"],
                    "total": counts["total"],
                    "accuracy": counts["correct"] / counts["total"] if counts["total"] > 0 else 0
                }

            # Auto-promotion metrics
            auto_promotion_metrics = {
                "enabled": self.qc_config.gold_auto_promote_enabled,
                "min_annotators": self.qc_config.gold_auto_promote_min_annotators,
                "agreement_threshold": self.qc_config.gold_auto_promote_agreement,
                "promoted_count": len(self.promoted_gold_items),
                "promoted_items": [
                    {
                        "item_id": item["id"],
                        "consensus_label": item["gold_label"],
                        "annotator_count": item["annotator_count"],
                        "promoted_at": item["promoted_at"]
                    }
                    for item in self.promoted_gold_items
                ],
                "candidates": self.get_promotion_candidates()[:20]  # Top 20 candidates
            }

            return {
                "attention_checks": attention_metrics,
                "gold_standards": gold_metrics,
                "auto_promotion": auto_promotion_metrics,
                "pre_annotation": {
                    "enabled": self.qc_config.pre_annotation_enabled,
                    "items_with_predictions": len(self.pre_annotations)
                }
            }


def writeback_prelabel_settings(config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """``model_training.writeback`` when it publishes prelabels, else None."""
    training = config.get('model_training') or {}
    if not isinstance(training, dict) or not training.get('enabled', False):
        return None
    writeback = training.get('writeback') or {}
    if not isinstance(writeback, dict) or not writeback.get('schemas'):
        return None
    return writeback


#: Types whose pre-filled answer ``pre_annotation.allow_modification: false``
#: locks. Their pre-fill is a plain ``{label: value}`` answer, so the save path
#: can compare a save against it. Other types (spans, canvases, rankings, ...)
#: stay editable.
LOCKABLE_PRE_ANNOTATION_TYPES = frozenset({"radio", "multiselect", "text", "likert",
                                           "slider", "number"})

#: Types whose pre-filled options each get a confidence badge.
_OPTION_BADGE_TYPES = frozenset({"radio", "multiselect", "likert"})


def _as_confidence(value) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if 0.0 <= value <= 1.0 else None


def prediction_confidence(predictions: Dict[str, Any], schema_name: str,
                          item_level: bool = True) -> Tuple[Optional[float], Dict[str, float]]:
    """``(confidence, {label: confidence})`` of a scheme's prediction.

    A prediction carries its confidence as ``{"label": ..., "confidence": c}``
    or a list of those (one per label or span). The scheme's confidence is the
    lowest of them. With none, a number under ``confidence`` at the top of the
    item's predictions (``{"sentiment": "positive", "confidence": 0.92}``)
    applies to every scheme of the item; *item_level* False skips it, for a
    study with a scheme named ``confidence``. Values outside 0-1 are ignored.
    """
    value = predictions.get(schema_name) if isinstance(predictions, dict) else None
    entries = value if isinstance(value, list) else [value] if isinstance(value, dict) else []
    by_label: Dict[str, float] = {}
    unnamed: List[float] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        confidence = _as_confidence(entry.get("confidence"))
        if confidence is None:
            continue
        name = entry.get("label") if entry.get("label") is not None else entry.get("name")
        if isinstance(name, (int, float)) and not isinstance(name, bool):
            name = str(int(name)) if float(name).is_integer() else str(name)
        if isinstance(name, str):
            by_label[name] = min(confidence, by_label.get(name, confidence))
        else:
            unnamed.append(confidence)
    found = list(by_label.values()) + unnamed
    if found:
        return min(found), by_label
    if item_level and isinstance(predictions, dict):
        return _as_confidence(predictions.get("confidence")), by_label
    return None, by_label


def _scheme_label_names(scheme: Dict[str, Any]) -> List[str]:
    return [label if isinstance(label, str) else (label or {}).get("name")
            for label in scheme.get("labels") or []
            if isinstance(label, str) or isinstance(label, dict)]


def seeded_label_values(scheme: Dict[str, Any], predicted_value: Any) -> Dict[str, str]:
    """``{label: value}``: what the annotation page pre-fills for one scheme
    of a lockable type from its prediction, or ``{}`` when nothing would be
    pre-filled.

    Mirrors the pre-fill in ``flask_server.render_page_with_annotations``,
    which is what the page then saves. A radio group shows one choice, so of
    several predicted names only the last is kept, as the page keeps it.
    """
    from potato.flask_server import _prelabel_names  # noqa: cross-import
    atype = scheme.get("annotation_type")
    if atype in ("radio", "multiselect") or (atype == "likert" and "labels" in scheme):
        order = _scheme_label_names(scheme)
        predicted = set(_prelabel_names(predicted_value))
        # In the scheme's order: of several predicted names the page checks
        # each radio in turn, and the browser keeps the last one checked.
        names = [n for n in order if n in predicted]
        if atype != "multiselect" and names:
            names = names[-1:]
        return {n: n for n in names}
    if atype == "text":
        if "labels" in scheme:
            return {}
        text = prelabel_text(predicted_value)
        return {"text_box": text} if text else {}
    if atype in ("likert", "slider", "number"):
        if isinstance(predicted_value, (dict, list)):
            names = _prelabel_names(predicted_value)
            predicted_value = names[0] if names else ""
        if predicted_value in (None, ""):
            return {}
        if atype == "likert":
            point = predicted_value
            if isinstance(point, float) and point.is_integer():
                point = int(point)
            point = str(point).strip()
            return {point: point}
        return {("number" if atype == "number" else "slider"): str(predicted_value)}
    return {}


def prelabel_text(predicted_value: Any) -> str:
    """The text a text question is pre-filled with: the prediction itself,
    or its label/name/value when it is a ``{"label": ..., "confidence": ...}``
    record (whose Python repr was pre-filled before)."""
    if isinstance(predicted_value, dict):
        for key in ("label", "name", "value", "text"):
            if predicted_value.get(key) not in (None, ""):
                return str(predicted_value[key])
        return ""
    if isinstance(predicted_value, list):
        return " ".join(prelabel_text(v) for v in predicted_value if prelabel_text(v))
    return "" if predicted_value is None else str(predicted_value)


def seeds_in_effect(schemes: Dict[str, Dict[str, Any]], stored: Any,
                    pre_annotation_data: Any) -> set:
    """The schemes whose model answer the page is showing for this
    annotator: all of them when the annotator has stored nothing on the item
    (the page pre-fills then), else only those whose stored answer is still
    the pre-filled one. A question the annotator answered some other way
    before the lock, or that was never pre-filled because they saved another
    question first, is not locked or badged: they never saw the model's
    answer there."""
    if not isinstance(pre_annotation_data, dict):
        return set()
    names = {n for n in pre_annotation_data if n in schemes}
    if not stored:
        return names
    shown = set()
    for name in names:
        seeded = seeded_label_values(schemes[name], pre_annotation_data[name])
        have = stored.get(name) if isinstance(stored, dict) else None
        if not seeded or not isinstance(have, dict):
            continue
        have = {str(k): v for k, v in have.items() if v not in (None, "", False)}
        if set(have) == set(seeded) and all(_same_answer(seeded[k], have[k]) for k in have):
            shown.add(name)
    return shown


def _same_answer(expected: Any, actual: Any) -> bool:
    """Whether a saved value is the pre-filled one: the same text, or the
    same number (a range input reports ``4`` for a pre-filled ``4.0``)."""
    a, b = str(expected).strip(), str(actual).strip()
    if a == b:
        return True
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return False


def _percent(value: float) -> str:
    return f"{round(value * 100)}%"


def _dom_safe(name: str) -> str:
    from potato.server_utils.unicode_names import is_name_char
    # Letters of every script stay, so two Arabic scheme names of the same
    # length do not give the same element id.
    return "".join(ch if ch in "_-" or is_name_char(ch) else "-" for ch in str(name))


def _add_option_badge(soup, form, schema: str, label_name: str, confidence: float,
                      threshold: Optional[float]) -> bool:
    """Put a confidence badge in the label of a pre-filled option."""
    field = form.find("input", attrs={"schema": schema, "label_name": label_name})
    if field is None:
        return False
    label = form.find("label", attrs={"for": field.get("id")}) if field.get("id") else None
    target = label if label is not None else field.parent
    if target is None:
        return False
    low = threshold is not None and confidence < threshold
    badge = soup.new_tag("span", attrs={
        "class": "pre-annotation-badge" + (" is-low" if low else ""),
        "data-confidence": f"{confidence:.4g}",
        "title": f"Model suggestion, {_percent(confidence)} confidence"
                 + (" (low)" if low else ""),
    })
    badge.string = f"Model {_percent(confidence)}" + (", low" if low else "")
    target.append(" ")
    target.append(badge)
    return True


def quality_control_needed(config: Dict[str, Any]) -> bool:
    """Whether anything in the config needs the quality-control manager."""
    return bool(
        (config.get('attention_checks') or {}).get('enabled', False)
        or (config.get('gold_standards') or {}).get('enabled', False)
        or (config.get('pre_annotation') or {}).get('enabled', False)
        or writeback_prelabel_settings(config))


def init_quality_control_manager(config: Dict[str, Any], base_dir: str) -> QualityControlManager:
    """Initialize the singleton QualityControlManager."""
    global _QUALITY_CONTROL_MANAGER

    with _QUALITY_CONTROL_LOCK:
        if _QUALITY_CONTROL_MANAGER is None:
            _QUALITY_CONTROL_MANAGER = QualityControlManager(config, base_dir)

    return _QUALITY_CONTROL_MANAGER


def get_quality_control_manager() -> Optional[QualityControlManager]:
    """Get the singleton QualityControlManager instance."""
    return _QUALITY_CONTROL_MANAGER


def clear_quality_control_manager():
    """Clear the singleton (for testing)."""
    global _QUALITY_CONTROL_MANAGER
    with _QUALITY_CONTROL_LOCK:
        _QUALITY_CONTROL_MANAGER = None


def count_dataset_items(instance_ids) -> int:
    """How many of these ids came out of the dataset rather than the platform.

    Attention checks and gold items are injected into an annotator's queue by
    the platform, not drawn from the item pool, but they land in
    ``instance_id_ordering`` and in the annotated set like anything else.
    Anything that compares one of those collections against
    ``max_annotations_per_user`` has to discount them, or every injected check
    costs the annotator one real item -- and the only visible sign is a progress
    bar that ends early.

    Two places do that comparison, and they must agree: assignment top-up in
    ``ItemStateManager`` and the completion check in
    ``UserState.has_remaining_assignments``. When only one of them discounted,
    the server kept assigning a twelfth item that the annotator was never
    allowed to reach.
    """
    instance_ids = list(instance_ids or [])
    manager = get_quality_control_manager()
    if manager is None:
        return len(instance_ids)
    return sum(
        1 for instance_id in instance_ids
        if not (manager.is_attention_check(instance_id)
                or manager.is_gold_standard(instance_id))
    )
