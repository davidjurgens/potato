"""
User State Management Module

User state tracking and management: progress through annotation phases, instance
assignments, annotation storage, and persistence.

Key Components:
- UserStateManager: Singleton manager for all user states
- UserState: Abstract interface for user state implementations
- InMemoryUserState: In-memory implementation of user state
- MysqlUserState: Database-backed implementation (placeholder)

The system supports:
- Multi-phase annotation workflows (consent, instructions, training, annotation, post-study)
- Instance assignment and navigation
- Annotation storage (labels and spans)
- Progress tracking and statistics
- State persistence to disk
- Active learning integration
- Behavioral data collection

User states track:
- Current phase and page in the annotation workflow
- Assigned instances and current position
- Completed annotations (labels and spans)
- Timing information and statistics
- Pre-study and consent status
- Assignment limits and progress
"""

from __future__ import annotations

import json
import datetime
from collections import defaultdict, OrderedDict
import logging
import os
import threading
from typing import Optional, Dict, Any, List, Tuple, Set

from potato.authentication import UserAuthenticator
from potato.phase import UserPhase
from potato.item_state_management import get_item_state_manager, Item, SpanAnnotation, Label, SpanLink, EventAnnotation
from potato.annotation_history import AnnotationAction, AnnotationHistoryManager
from dataclasses import dataclass

def upgrade_flow_record(rec: dict) -> dict:
    """Read a flow record written before runtime phases replaced the jsPsych
    phase: its ``jspsych`` page records become ``runtimes`` (kind jspsych)."""
    old = rec.get("jspsych") if isinstance(rec, dict) else None
    if isinstance(old, dict):
        runtimes = rec.setdefault("runtimes", {})
        for page, run in old.items():
            if isinstance(run, dict) and page not in runtimes:
                runtimes[page] = dict(run, kind=run.get("kind", "jspsych"))
        del rec["jspsych"]
    return rec


@dataclass
class TrainingState:
    """
    Data class for tracking training phase state and performance.

    This class encapsulates training metrics for individual users,
    including completed questions, correct answers, attempts, and
    pass/fail status.

    Training Strategies Supported:
    1. min_correct: Pass after N correct answers (regardless of mistakes)
    2. require_all_correct: Must get all questions correct
    3. max_mistakes: Fail after N total mistakes (kicked out)
    4. max_mistakes_per_question: Fail after N mistakes on any single question
    5. allow_retry: Allow retrying incorrect answers
    """
    completed_questions: Dict[str, Dict[str, Any]]  # instance_id -> {correct: bool, attempts: int, explanation: str}
    total_correct: int
    total_attempts: int
    total_mistakes: int  # Track total incorrect answers
    passed: bool
    failed: bool
    current_question_index: int
    training_instances: List[str]  # List of training instance IDs
    show_feedback: bool  # Whether to show feedback on the current question
    feedback_message: str  # The feedback message to display
    allow_retry: bool  # Whether to allow retry for the current question
    max_mistakes: int  # Maximum mistakes allowed before failure (-1 = unlimited)
    max_mistakes_per_question: int  # Maximum mistakes per question before failure (-1 = unlimited)

    @staticmethod
    def counts_retries(config: Optional[Dict[str, Any]]) -> bool:
        """Whether the study's `passing_criteria.count_retries` is set."""
        training = (config or {}).get('training') or {}
        criteria = training.get('passing_criteria') or {}
        return criteria.get('count_retries') is True

    def __init__(self, max_mistakes: int = -1, max_mistakes_per_question: int = -1):
        """
        Initialize TrainingState.

        Args:
            max_mistakes: Maximum total mistakes allowed before failure (-1 = unlimited)
            max_mistakes_per_question: Maximum mistakes per question before failure (-1 = unlimited)
        """
        self.completed_questions = {}
        self.total_correct = 0
        self.total_attempts = 0
        self.total_mistakes = 0
        self.passed = False
        self.failed = False
        self.current_question_index = 0
        self.training_instances = []
        self.show_feedback = False
        self.feedback_message = ""
        self.feedback_type = "info"
        # Drives the feedback banner's styling: success | error | warning | info.
        self.feedback_type = "info"
        self.allow_retry = False
        self.max_mistakes = max_mistakes
        self.max_mistakes_per_question = max_mistakes_per_question

        # Per-category performance tracking for category-based assignment
        # Maps category name -> {'correct': int, 'total': int}
        self.category_scores: Dict[str, Dict[str, int]] = {}

        # How many times this annotator has started the training: 1, plus
        # one per repeat_training restart. passing_criteria.max_attempts caps it.
        self.rounds_started = 1

    def add_answer(self, instance_id: str, is_correct: bool, attempts: int, explanation: str = "") -> None:
        """Add a training answer and update statistics."""
        # Track previous state for this question
        prev_attempts = 0
        prev_correct = False
        if instance_id in self.completed_questions:
            prev_attempts = self.completed_questions[instance_id].get('attempts', 0)
            prev_correct = self.completed_questions[instance_id].get('correct', False)

        self.completed_questions[instance_id] = {
            'correct': is_correct,
            'attempts': attempts,
            'explanation': explanation
        }

        # Update total correct (only if this is newly correct)
        if is_correct and not prev_correct:
            self.total_correct += 1

        # Update total attempts
        self.total_attempts = attempts - prev_attempts + self.total_attempts

        # Update total mistakes
        if not is_correct:
            self.total_mistakes += 1

    def record_mistake(self, instance_id: str) -> None:
        """Record a mistake for tracking purposes without adding a full answer."""
        self.total_mistakes += 1
        if instance_id in self.completed_questions:
            self.completed_questions[instance_id]['attempts'] = \
                self.completed_questions[instance_id].get('attempts', 0) + 1
        else:
            self.completed_questions[instance_id] = {
                'correct': False,
                'attempts': 1,
                'explanation': ''
            }

    def get_mistakes_for_question(self, instance_id: str) -> int:
        """Get the number of mistakes (incorrect attempts) for a specific question."""
        if instance_id not in self.completed_questions:
            return 0
        question_data = self.completed_questions[instance_id]
        # If correct, mistakes = attempts - 1; if not correct, mistakes = attempts
        if question_data.get('correct', False):
            return question_data.get('attempts', 1) - 1
        return question_data.get('attempts', 0)

    def get_total_mistakes(self) -> int:
        """Get the total number of mistakes across all questions."""
        return self.total_mistakes

    def should_fail_due_to_mistakes(self) -> bool:
        """Check if the user should fail due to too many mistakes."""
        if self.max_mistakes > 0 and self.total_mistakes >= self.max_mistakes:
            return True
        return False

    def should_fail_question_due_to_mistakes(self, instance_id: str) -> bool:
        """Check if the user should fail due to too many mistakes on a single question."""
        if self.max_mistakes_per_question > 0:
            question_mistakes = self.get_mistakes_for_question(instance_id)
            if question_mistakes >= self.max_mistakes_per_question:
                return True
        return False

    def set_max_mistakes(self, max_mistakes: int) -> None:
        """Set the maximum number of total mistakes allowed."""
        self.max_mistakes = max_mistakes

    def set_max_mistakes_per_question(self, max_mistakes_per_question: int) -> None:
        """Set the maximum number of mistakes allowed per question."""
        self.max_mistakes_per_question = max_mistakes_per_question

    def get_question_stats(self, instance_id: str) -> Optional[Dict[str, Any]]:
        """Get statistics for a specific training question."""
        return self.completed_questions.get(instance_id)

    def has_completed_question(self, instance_id: str) -> bool:
        """Check if a training question has been completed."""
        return instance_id in self.completed_questions

    def get_correct_answer_count(self) -> int:
        """Questions answered correctly, including on a retry."""
        return self.total_correct

    def get_first_try_correct_count(self) -> int:
        """Questions answered correctly with no mistake before it.

        Read from the per-question records rather than kept as a counter, so a
        state saved before this existed, a restarted round and a calibration
        reset all give the right number.
        """
        return sum(1 for q in self.completed_questions.values()
                   if q.get('correct') and q.get('attempts', 1) <= 1)

    def get_scored_correct_count(self, count_retries: bool = False) -> int:
        """The number `min_correct` and `require_all_correct` are checked against.

        With retries allowed, every question is eventually answered correctly,
        so counting retries let anyone pass by trying each option in turn.
        Only first attempts count unless `passing_criteria.count_retries` is set.
        """
        return self.total_correct if count_retries else self.get_first_try_correct_count()

    def get_total_attempts(self) -> int:
        """Get the total number of attempts across all questions."""
        return self.total_attempts

    def is_passed(self) -> bool:
        """Check if the user has passed training."""
        return self.passed

    def is_failed(self) -> bool:
        """Check if the user has failed training."""
        return self.failed

    def set_passed(self, passed: bool) -> None:
        """Set the passed status."""
        self.passed = passed

    def set_failed(self, failed: bool) -> None:
        """Set the failed status."""
        self.failed = failed

    def get_current_question_index(self) -> int:
        """Get the current question index."""
        return self.current_question_index

    def set_current_question_index(self, index: int) -> None:
        """Set the current question index."""
        self.current_question_index = index

    def get_training_instances(self) -> List[str]:
        """Get the list of training instance IDs."""
        return self.training_instances

    def set_training_instances(self, instances: List[str]) -> None:
        """Set the list of training instance IDs."""
        self.training_instances = instances

    def set_feedback(self, show_feedback: bool, message: str, allow_retry: bool,
                     feedback_type: str = "info") -> None:
        """Set feedback state for the current question."""
        self.show_feedback = show_feedback
        self.feedback_message = message
        self.allow_retry = allow_retry
        self.feedback_type = feedback_type

    def clear_feedback(self) -> None:
        """Clear feedback state."""
        self.show_feedback = False
        self.feedback_message = ""
        self.feedback_type = "info"
        self.allow_retry = False

    # =========================================================================
    # Category Performance Tracking Methods
    # =========================================================================

    def record_category_answer(self, categories: List[str], is_correct: bool) -> None:
        """
        Record an answer for category performance tracking.

        This should be called when a training question is answered. Each category
        that the training question belongs to will have its score updated.

        Args:
            categories: List of category names the training question belongs to
            is_correct: Whether the answer was correct
        """
        for category in categories:
            if category not in self.category_scores:
                self.category_scores[category] = {'correct': 0, 'total': 0}

            self.category_scores[category]['total'] += 1
            if is_correct:
                self.category_scores[category]['correct'] += 1

    def get_category_score(self, category: str) -> Dict[str, Any]:
        """
        Get the performance score for a specific category.

        Args:
            category: The category name

        Returns:
            Dictionary with 'correct', 'total', and 'accuracy' keys
        """
        if category not in self.category_scores:
            return {'correct': 0, 'total': 0, 'accuracy': 0.0}

        score = self.category_scores[category]
        total = score['total']
        correct = score['correct']
        accuracy = correct / total if total > 0 else 0.0

        return {
            'correct': correct,
            'total': total,
            'accuracy': accuracy
        }

    def get_all_category_scores(self) -> Dict[str, Dict[str, Any]]:
        """
        Get performance scores for all categories.

        Returns:
            Dictionary mapping category names to their scores
        """
        result = {}
        for category in self.category_scores:
            result[category] = self.get_category_score(category)
        return result

    def get_qualified_categories(self, threshold: float = 0.7, min_questions: int = 1) -> List[str]:
        """
        Get list of categories the user has qualified for based on performance.

        Args:
            threshold: Minimum accuracy required to qualify (0.0 to 1.0)
            min_questions: Minimum number of questions answered in category

        Returns:
            List of category names the user qualifies for
        """
        qualified = []
        for category, score in self.category_scores.items():
            if score['total'] >= min_questions:
                accuracy = score['correct'] / score['total'] if score['total'] > 0 else 0.0
                if accuracy >= threshold:
                    qualified.append(category)
        return qualified

    def get_category_qualification_details(self, threshold: float = 0.7, min_questions: int = 1) -> Dict[str, Dict[str, Any]]:
        """
        Get detailed qualification status for all categories.

        Args:
            threshold: Minimum accuracy required to qualify
            min_questions: Minimum number of questions answered in category

        Returns:
            Dictionary mapping category names to qualification details
        """
        result = {}
        for category, score in self.category_scores.items():
            total = score['total']
            correct = score['correct']
            accuracy = correct / total if total > 0 else 0.0
            qualified = total >= min_questions and accuracy >= threshold

            result[category] = {
                'correct': correct,
                'total': total,
                'accuracy': accuracy,
                'qualified': qualified,
                'meets_threshold': accuracy >= threshold,
                'meets_min_questions': total >= min_questions
            }
        return result

    def to_dict(self) -> Dict[str, Any]:
        """Convert training state to dictionary for serialization."""
        return {
            'completed_questions': self.completed_questions,
            'total_correct': self.total_correct,
            'total_attempts': self.total_attempts,
            'total_mistakes': self.total_mistakes,
            'passed': self.passed,
            'failed': self.failed,
            'current_question_index': self.current_question_index,
            'training_instances': self.training_instances,
            'show_feedback': self.show_feedback,
            'feedback_type': self.feedback_type,
            'feedback_message': self.feedback_message,
            'allow_retry': self.allow_retry,
            'max_mistakes': self.max_mistakes,
            'max_mistakes_per_question': self.max_mistakes_per_question,
            'category_scores': self.category_scores,
            'rounds_started': self.rounds_started,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'TrainingState':
        """Create training state from dictionary."""
        training_state = cls()
        training_state.completed_questions = data.get('completed_questions', {})
        training_state.total_correct = data.get('total_correct', 0)
        training_state.total_attempts = data.get('total_attempts', 0)
        training_state.total_mistakes = data.get('total_mistakes', 0)
        training_state.passed = data.get('passed', False)
        training_state.failed = data.get('failed', False)
        training_state.current_question_index = data.get('current_question_index', 0)
        training_state.training_instances = data.get('training_instances', [])
        training_state.show_feedback = data.get('show_feedback', False)
        training_state.feedback_type = data.get('feedback_type', 'info')
        training_state.feedback_message = data.get('feedback_message', "")
        training_state.allow_retry = data.get('allow_retry', False)
        training_state.max_mistakes = data.get('max_mistakes', -1)
        training_state.max_mistakes_per_question = data.get('max_mistakes_per_question', -1)
        training_state.category_scores = data.get('category_scores', {})
        training_state.rounds_started = int(data.get('rounds_started', 1) or 1)
        return training_state

# The MySQL backend is imported only when a config asks for it (see
# UserStateManager.__init__). A module-level import here was circular:
# potato.database.mysql_user_state subclasses UserState from this module, which
# was still half-initialised, and the swallowed ImportError left the backend
# off in every install while the server quietly wrote to files instead.

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
logging.basicConfig()



# Singleton instance of the user state manager with thread-safe lock
USER_STATE_MANAGER = None
_USER_STATE_MANAGER_LOCK = threading.Lock()

def init_user_state_manager(config: dict) -> UserStateManager:
    """
    Initialize the singleton UserStateManager instance.

    This function creates the global UserStateManager that will be shared
    across all users. It's designed to be called once during application startup.
    Thread-safe initialization using double-checked locking pattern.

    Args:
        config: Configuration dictionary containing user management settings

    Returns:
        UserStateManager: The initialized singleton instance
    """
    global USER_STATE_MANAGER

    # Double-checked locking for thread safety
    if USER_STATE_MANAGER is None:
        with _USER_STATE_MANAGER_LOCK:
            # Check again inside the lock
            if USER_STATE_MANAGER is None:
                USER_STATE_MANAGER = UserStateManager(config)
    return USER_STATE_MANAGER

def clear_user_state_manager():
    """
    Clear the singleton user state manager instance (for testing).

    This function is primarily used for testing purposes to reset the
    global state between test runs. Thread-safe.
    """
    global USER_STATE_MANAGER
    with _USER_STATE_MANAGER_LOCK:
        USER_STATE_MANAGER = None

def get_user_state_manager() -> UserStateManager:
    """
    Get the singleton UserStateManager instance.

    Returns:
        UserStateManager: The singleton instance

    Raises:
        ValueError: If the manager has not been initialized
    """
    global USER_STATE_MANAGER
    if USER_STATE_MANAGER is None:
        raise ValueError('User state manager has not been initialized')
    return USER_STATE_MANAGER

class UserStateManager:
    """
    Manages all user states in the annotation system.

    This singleton class provides centralized management of all user states,
    including user creation, state tracking, phase management, and persistence.
    It coordinates with the ItemStateManager for instance assignments and
    supports various annotation workflows.
    """


    def __init__(self, config: dict):
        """
        Initialize the user state manager.

        Args:
            config: Configuration dictionary containing user management settings
        """
        self.config = config

        # Declared non-human raters, keyed by the user id they annotate under.
        # Parsed once: a live config edit does not reach a running study
        # anyway, and re-parsing per user would put a config walk in add_user.
        from potato.annotator_origin import parse_machine_annotators
        self._machine_annotator_roster = parse_machine_annotators(config)

        self.user_to_annotation_state = {}
        self.task_assignment = {}
        self.prolific_study = None
        self.phase_type_to_name_to_page = defaultdict(OrderedDict)
        self._configured_phase_sequence_cache: Optional[tuple[UserPhase, ...]] = None
        self._configured_phase_index_cache: Dict[UserPhase, int] = {}
        self._phase_page_order_cache: Dict[UserPhase, tuple[str, ...]] = {}
        self._phase_page_index_cache: Dict[UserPhase, Dict[str, int]] = {}

        # Thread-safe lock for shared state access
        self._state_lock = threading.RLock()

        # TODO: load this from the config
        self.max_annotations_per_user = -1

        # Per-annotator workload quota: { default, by_user, by_user_role }.
        # Used by _resolve_user_quota() when creating new user states.
        self.per_annotator_quota = config.get("per_annotator_quota") or {}
        # Roles map (configurable): user_id -> role name. Read from the
        # standard user_roles config block; absent users fall through to the
        # default in by_user_role.
        self.user_roles = config.get("user_roles") or {}

        # Database support
        self.db_manager = None
        self.use_database = False

        self._mysql_user_state_cls = None

        # A researcher who configured MySQL expects the annotations there.
        # Falling back to files when the driver is missing or the server is
        # unreachable leaves them with an empty database and no warning, so
        # both stop the server instead.
        db_config = config.get('database')
        if isinstance(db_config, dict) and db_config.get('type') == 'mysql':
            try:
                from potato.database import DatabaseManager, MysqlUserState
            except ImportError as e:
                raise RuntimeError(
                    "database.type is 'mysql', but the MySQL driver is not "
                    f"installed ({e}). Install it with: "
                    "pip install 'potato-annotation[mysql]'") from e
            try:
                self.db_manager = DatabaseManager(config)
                self.db_manager.create_tables()
            except Exception as e:
                raise RuntimeError(
                    f"database.type is 'mysql', but the database at "
                    f"{db_config.get('host')}:{db_config.get('port', 3306)} could "
                    f"not be used: {e}. Potato does not fall back to files when "
                    "a database is configured; fix the connection or remove the "
                    "database block.") from e
            self._mysql_user_state_cls = MysqlUserState
            self.use_database = True
            logger.info("Initialized MySQL database backend")
            # The experiment-design record (conditions, page orders, skips,
            # screen-outs, jsPsych run summaries) and timed-trial records are
            # kept on the file backend only, like presentation_order.
            from potato.server_utils.phase_flow import has_flow_rules
            if (config.get("conditions") or has_flow_rules(config)
                    or (config.get("trial_timing") or {}).get("enabled")):
                logger.warning(
                    "database.type is mysql: condition assignments, page orders, "
                    "screen-outs and timed-trial records are not stored in MySQL "
                    "and are lost on restart. Use the file backend for experiment designs.")

        self.logger = logging.getLogger(__name__)
        # setting to debug
        self.logger.setLevel(logging.DEBUG)
        logging.basicConfig()

        # Arrival counter for Latin-square page orders in a study without
        # conditions (with conditions, the within-cell number is used).
        self._latin_lock = threading.Lock()
        self._latin_next = 0

        # Between-subjects conditions. Owned here, not as a module singleton,
        # so a new config gets a new assigner.
        self.condition_assigner = None
        if config.get("conditions"):
            from potato.server_utils.experiment_conditions import ConditionAssigner
            self.condition_assigner = ConditionAssigner(config)

        # Auto-export configuration
        export_formats = config.get("export_annotation_format", [])
        if isinstance(export_formats, str):
            export_formats = [export_formats] if export_formats else []
        self._auto_export_formats = export_formats
        self._auto_export_interval = config.get("auto_export_interval", 60)
        self._last_auto_export_time = 0

    def add_phase(self, phase_type: UserPhase, phase_name: str, page_fname: str):
        """
        Add a phase page to the phase mapping.

        Args:
            phase_type: The type of phase (e.g., CONSENT, INSTRUCTIONS)
            phase_name: The name of the page within the phase
            page_fname: The filename of the HTML page
        """
        self._ensure_phase_caches()
        self.phase_type_to_name_to_page[phase_type][phase_name] = page_fname
        self._configured_phase_sequence_cache = None
        self._configured_phase_index_cache = {}
        self._phase_page_order_cache.pop(phase_type, None)
        self._phase_page_index_cache.pop(phase_type, None)

    def invalidate_phase_caches(self) -> None:
        """Drop the derived phase caches after `config["phases"]` is edited.

        The phase loader prunes undefined names out of `phases.order`, and the
        sequence/page caches are derived from that list, so anything cached
        before the prune describes a config that no longer exists.
        """
        self._ensure_phase_caches()
        self._configured_phase_sequence_cache = None
        self._configured_phase_index_cache = {}
        self._phase_page_order_cache = {}
        self._phase_page_index_cache = {}

    def _ensure_phase_caches(self) -> None:
        """Initialize derived phase caches when older tests bypass __init__."""
        if not hasattr(self, "_configured_phase_sequence_cache"):
            self._configured_phase_sequence_cache = None
        if not hasattr(self, "_configured_phase_index_cache"):
            self._configured_phase_index_cache = {}
        if not hasattr(self, "_phase_page_order_cache"):
            self._phase_page_order_cache = {}
        if not hasattr(self, "_phase_page_index_cache"):
            self._phase_page_index_cache = {}

    def _get_phase_pages(self, phase: UserPhase) -> tuple[str, ...]:
        """Return cached page ordering for a phase, using config order."""
        self._ensure_phase_caches()
        if phase not in self._phase_page_order_cache:
            pages = self._get_phase_pages_from_config_order(phase)
            self._phase_page_order_cache[phase] = pages
            self._phase_page_index_cache[phase] = {p: i for i, p in enumerate(pages)}
        return self._phase_page_order_cache[phase]

    def _get_phase_pages_from_config_order(self, phase: UserPhase) -> tuple[str, ...]:
        """Derive page ordering from config phases.order when available.

        Falls back to registration order (OrderedDict insertion order) when
        the config does not specify a phases.order list.
        """
        registered = self.phase_type_to_name_to_page.get(phase, {})
        if not registered:
            return ()

        phases_config = self.config.get("phases")
        if not isinstance(phases_config, dict) or "order" not in phases_config:
            return tuple(registered.keys())

        ordered: list[str] = []
        for name in phases_config["order"]:
            entry = phases_config.get(name)
            if not isinstance(entry, dict):
                continue
            entry_type = entry.get("type", "")
            try:
                if UserPhase.fromstr(entry_type) == phase and name in registered:
                    ordered.append(name)
            except ValueError:
                continue

        # Append any registered pages not represented in config order.
        for name in registered:
            if name not in ordered:
                ordered.append(name)

        return tuple(ordered)

    def _resolve_user_quota(self, user_id: str) -> int:
        """
        Resolve the per-user annotation quota.

        Order:
            1. per_annotator_quota.by_user[user_id]
            2. per_annotator_quota.by_user_role[user_roles[user_id]]
            3. per_annotator_quota.default
            4. self.max_annotations_per_user (legacy global)
        """
        quota = self.per_annotator_quota or {}
        by_user = quota.get("by_user") or {}
        if user_id in by_user:
            return int(by_user[user_id])
        by_role = quota.get("by_user_role") or {}
        role = (self.user_roles or {}).get(user_id)
        if role and role in by_role:
            return int(by_role[role])
        if quota.get("default") is not None:
            return int(quota["default"])
        return self.max_annotations_per_user

    def add_user(self, user_id: str) -> UserState:
        """
        Add a new user to the user state manager (thread-safe).

        Args:
            user_id: Unique identifier for the new user

        Returns:
            UserState: The created user state object

        Raises:
            ValueError: If a user with the same ID already exists
        """
        with self._state_lock:
            logger.debug(f"=== ADD USER START ===")
            logger.debug(f"Adding user: {user_id}")
            logger.debug(f"Current users: {list(self.user_to_annotation_state.keys())}")
            logger.debug(f"User already exists: {user_id in self.user_to_annotation_state}")

            if user_id in self.user_to_annotation_state:
                logger.warning(f'User "{user_id}" already exists in the user state manager')
                raise ValueError(f'User "{user_id}" already exists in the user state manager')

            quota = self._resolve_user_quota(user_id)

            # Create appropriate user state based on configuration
            if self.use_database and self.db_manager:
                logger.debug(f"Creating MysqlUserState for user: {user_id} (quota={quota})")
                user_state = self._mysql_user_state_cls(user_id, quota, db_manager=self.db_manager)
            else:
                logger.debug(f"Creating InMemoryUserState for user: {user_id} (quota={quota})")
                user_state = InMemoryUserState(user_id, quota)

            self._apply_single_select_schemas(user_state)

            # Stamp a declared machine rater here rather than in /register or
            # /auth, so a machine that authenticates the ordinary way is still
            # recorded as one and neither login route needs to change.
            from potato.annotator_origin import stamp_user_state
            stamp_user_state(user_state, self._machine_annotator_roster)

            self.user_to_annotation_state[user_id] = user_state
            logger.debug(f"User state created and stored: {user_state}")
            logger.debug(f"Users after adding: {list(self.user_to_annotation_state.keys())}")
            logger.debug(f"=== ADD USER END ===")

        self.ensure_conditions(user_state)
        return user_state

    def ensure_conditions(self, user_state) -> Optional[dict]:
        '''Assign the participant a condition cell if a `conditions` block
        is configured and they have none yet. Returns their conditions.'''
        assigner = getattr(self, "condition_assigner", None)
        if assigner is None or user_state is None:
            return None
        # A declared machine rater is not a participant in the design.
        from potato.annotator_origin import is_machine
        if is_machine(user_state):
            return None
        users = self.get_all_users() if assigner.balance_on == "completed" else None
        return assigner.ensure(user_state, users)

    def _apply_single_select_schemas(self, user_state: UserState) -> None:
        """Tell a user state which schemas may hold at most one label (GH #167).

        The manager is the only object with the config, so it resolves the set once and
        hands it to the state rather than making the storage layer import config. The
        set spans the global annotation schemes, every cohort's schemes, and the
        SurveyFlow question schemes, so the invariant holds in every phase.
        """
        try:
            from potato.server_utils.schema_exclusivity import all_single_select_schema_names
            user_state._single_select_schemas = frozenset(
                all_single_select_schema_names(self.config)
            )
        except Exception as e:  # never block user creation on this
            logger.warning(f"Could not resolve single-select schemas: {e}")
            user_state._single_select_schemas = frozenset()

    def get_or_create_user(self, user_id: str) -> UserState:
        """
        Get a user from the user state manager, creating a new user if they don't exist.

        Args:
            user_id: Unique identifier for the user

        Returns:
            UserState: The user state object (existing or newly created)
        """
        if user_id not in self.user_to_annotation_state:
            self.logger.debug('Previously unknown user "%s"; creating new annotation state' % (user_id))
            user_state = self.add_user(user_id)
        else:
            user_state = self.user_to_annotation_state[user_id]
        return user_state

    def get_max_annotations_per_user(self) -> int:
        """
        Get the maximum number of items that each annotator should annotate.

        Returns:
            int: Maximum annotations per user (-1 for unlimited)
        """
        return self.max_annotations_per_user

    def set_max_annotations_per_user(self, max_annotations_per_user: int) -> None:
        """
        Set the maximum number of items that each annotator should annotate.

        Args:
            max_annotations_per_user: Maximum annotations per user (-1 for unlimited)
        """
        self.max_annotations_per_user = max_annotations_per_user

    def get_user_state(self, user_id: str) -> UserState:
        '''
        Gets a user from the user state manager or None if the user does not exist (thread-safe).'''
        with self._state_lock:
            if user_id not in self.user_to_annotation_state:
                # Load a stored state if there is one. An unknown user is
                # None: the database path used to create a row for any name
                # asked about, so admin lookups never 404'd.
                try:
                    user_state = None
                    if self.use_database and self.db_manager:
                        user_state = self._mysql_user_state_cls.load_from_db(
                            user_id, self.db_manager)
                    else:
                        from potato.server_utils.usernames import user_dir as _user_dir
                        output_annotation_dir = self.config["output_annotation_dir"]
                        user_dir = _user_dir(output_annotation_dir, user_id)
                        if os.path.exists(user_dir):
                            user_state = InMemoryUserState.load(user_dir)
                    # On a case-insensitive file system "Alice" opens alice's
                    # directory; that is not Alice's state.
                    if user_state is not None and user_state.get_user_id() == user_id:
                        self._prepare_loaded_state(user_state)
                        self.user_to_annotation_state[user_id] = user_state
                        return user_state
                except Exception as e:
                    logger.warning(f"Failed to load user state for {user_id}: {e}")

            return self.user_to_annotation_state.get(user_id)

    def get_all_users(self) -> list[UserState]:
        '''Gets all users from the user state manager (thread-safe).'''
        with self._state_lock:
            return list(self.user_to_annotation_state.values())

    def get_phase_html_fname(self, phase: UserPhase, page: str) -> str:
        '''Returns the filename of the page for the given phase and page name'''
        return self.phase_type_to_name_to_page[phase][page]

    def has_user(self, user_id: str) -> bool:
        '''Checks if a user exists in the user state manager'''
        return user_id in self.user_to_annotation_state

    def advance_phase(self, user_id: str) -> None:
        '''Moves the user to the next page in the current phase or the next phase.

        This is the one place a participant leaves a phase page, so it is
        where `exit_when` (screen-out) is checked and where pages hidden by
        `show_when` are recorded as skipped. See server_utils/phase_flow.py.
        '''
        from potato.server_utils import phase_flow
        user_state = self.get_user_state(user_id)
        # A participant loaded from disk never went through add_user.
        self.ensure_conditions(user_state)
        old_phase, old_page = user_state.get_current_phase_and_page()

        exit_spec = None
        skipped = []
        if old_page and old_phase not in (UserPhase.ANNOTATION, UserPhase.DONE,
                                          UserPhase.LOGIN):
            exit_spec = phase_flow.should_exit(self.config, user_state, old_page)

        if exit_spec:
            phase_flow.record_screen_out(user_state, old_page, exit_spec)
            try:
                user_state.set_prestudy_status(False)
            except AttributeError:
                user_state.prestudy_passed = False
            logger.info("User %s screened out on page '%s'", user_id, old_page)
            phase, page = UserPhase.DONE, None
        else:
            phase, page, skipped = self._next_flow_step(user_state)
            for skipped_phase, skipped_page in skipped:
                reason = ("machine_annotator"
                          if phase_flow.machine_skips_phase(
                              self.config, user_state, skipped_phase, skipped_page)
                          else None)
                phase_flow.record_skip(user_state, skipped_phase, skipped_page,
                                       reason=reason)
        from potato.server_utils.reentry import note_poststudy_page_left
        noted = note_poststudy_page_left(user_state, old_phase, old_page)
        user_state.advance_to_phase(phase, page)

        # A skip, a screen-out or a post-study page left is part of the study
        # record, and most callers redirect without saving, so it would
        # otherwise only reach disk on the participant's next answer -- never,
        # for a screen-out or the last post-study page.
        if exit_spec or skipped or noted:
            try:
                self.save_user_state(user_state)
            except Exception as e:
                logger.warning("Could not save flow record for %s: %s", user_id, e)

        # Emit webhook if phase changed
        if phase != old_phase:
            from potato.webhooks import get_webhook_emitter
            _wh = get_webhook_emitter()
            if _wh:
                from potato.webhooks.events import (
                    USER_PHASE_COMPLETED,
                    build_phase_completed_payload,
                )
                _wh.emit(
                    USER_PHASE_COMPLETED,
                    build_phase_completed_payload(
                        user_id=user_id,
                        phase_name=old_phase.value if hasattr(old_phase, 'value') else str(old_phase),
                        next_phase=phase.value if hasattr(phase, 'value') else str(phase),
                    ),
                )

    def retreat_phase(self, user_id: str) -> bool:
        '''Moves the user to the previous page in the current phase, or to the
        previous configured phase if ``allow_phase_back_navigation`` is enabled.

        Returns True if the user was moved, False if navigation was blocked.
        '''
        user_state = self.get_user_state(user_id)
        cur_phase, cur_page = user_state.get_current_phase_and_page()
        prev_phase, prev_page = self.get_prev_user_phase_page(user_id)

        # If the target is a different phase, only allow when config permits
        if prev_phase != cur_phase:
            if not self.config.get('allow_phase_back_navigation', False):
                return False

        # Don't move if we'd stay in the same place
        if prev_phase == cur_phase and prev_page == cur_page:
            return False

        if (cur_phase in (UserPhase.POSTSTUDY, UserPhase.DONE)
                and prev_phase not in (UserPhase.POSTSTUDY, UserPhase.DONE)):
            # Back out of the post-study pages: their later answers are
            # marked, and they go through those pages again (finished=False).
            from potato.server_utils.reentry import record_reentry
            record_reentry(user_state, finished=False)
        user_state.advance_to_phase(prev_phase, prev_page)
        return True

    def _get_configured_phase_sequence(self) -> list:
        '''Return the ordered list of UserPhase enums derived from the config.

        If ``phases.order`` is present in the config, that order is used
        (with ``UserPhase.ANNOTATION`` appended if missing).  Otherwise
        falls back to the enum declaration order filtered to phases that
        have registered page templates.
        '''
        self._ensure_phase_caches()
        if self._configured_phase_sequence_cache is not None:
            return list(self._configured_phase_sequence_cache)

        if "phases" in self.config and "order" in self.config["phases"]:
            config_phase_order = self.config["phases"]["order"]
            config_phases = []
            for phase_name in config_phase_order:
                if phase_name == "annotation":
                    if UserPhase.ANNOTATION not in config_phases:
                        config_phases.append(UserPhase.ANNOTATION)
                elif phase_name in self.config["phases"]:
                    phase_cfg = self.config["phases"][phase_name]
                    phase_type_str = (
                        phase_cfg.get("type") if isinstance(phase_cfg, dict) else None
                    )
                    # Fall back to inferring the type from the phase name
                    # when no explicit `type` is given (matches the phase
                    # loader in flask_server.py).
                    try:
                        phase_type = UserPhase.fromstr(phase_type_str or phase_name)
                    except ValueError:
                        continue
                    if phase_type in self.phase_type_to_name_to_page:
                        if phase_type not in config_phases:
                            config_phases.append(phase_type)

            if UserPhase.ANNOTATION not in config_phases:
                config_phases.append(UserPhase.ANNOTATION)
            configured = tuple(config_phases)
        else:
            configured = tuple(p for p in list(UserPhase) if p in self.phase_type_to_name_to_page)

        self._configured_phase_sequence_cache = configured
        self._configured_phase_index_cache = {phase: i for i, phase in enumerate(configured)}
        return list(configured)

    def pages_for_user(self, user_state, phase: UserPhase) -> tuple[str, ...]:
        '''The phase's pages in the order this participant sees them.

        The configured order, with any `phases.counterbalance` groups
        permuted for this participant. Pages hidden by `show_when` are still
        listed; visibility is decided when the participant moves.
        '''
        from potato.server_utils.phase_flow import apply_counterbalance, uses_latin_square
        if uses_latin_square(self.config):
            self.ensure_latin_ordinal(user_state)
        return apply_counterbalance(self.config, user_state, phase,
                                    self._get_phase_pages(phase))

    def ensure_latin_ordinal(self, user_state) -> None:
        """Give the participant an arrival number for Latin-square rows.

        With conditions configured, the condition assigner's within-cell
        number does this job. Without them, a study-wide counter does, rebuilt
        from saved states at boot (rebuild_latin_counter).
        """
        from potato.server_utils.phase_flow import flow_record
        rec = flow_record(user_state)
        if getattr(self, "condition_assigner", None) is not None:
            self.ensure_conditions(user_state)
            if isinstance(rec.get("cell_ordinal"), int):
                return
        if isinstance(rec.get("latin_ordinal"), int):
            return
        if not hasattr(self, "_latin_lock"):
            self._latin_lock = threading.Lock()
            self._latin_next = 0
        with self._latin_lock:
            if not isinstance(rec.get("latin_ordinal"), int):
                rec["latin_ordinal"] = self._latin_next
                self._latin_next += 1

    def rebuild_latin_counter(self) -> None:
        from potato.server_utils.phase_flow import flow_record
        top = -1
        for us in self.get_all_users():
            value = flow_record(us).get("latin_ordinal")
            if isinstance(value, int):
                top = max(top, value)
        self._latin_next = top + 1

    def _flow_steps(self, user_state) -> list[tuple[UserPhase, Optional[str]]]:
        '''Every (phase, page) step of the study for this participant, in order.

        ANNOTATION is one step with no page: the annotate route owns it.
        '''
        steps = []
        for phase in self._get_configured_phase_sequence():
            if phase == UserPhase.ANNOTATION:
                steps.append((phase, None))
                continue
            pages = self.pages_for_user(user_state, phase)
            if pages:
                steps.extend((phase, p) for p in pages)
            else:
                steps.append((phase, None))
        return steps

    @staticmethod
    def _locate_step(steps, phase, page) -> Optional[tuple[int, int]]:
        '''(first, last) step indices for the participant's position.

        An exact (phase, page) match gives (i, i). A phase that is in the
        sequence but whose page is not (None, or a page removed from the
        config) gives the span of that phase's steps, so moving forward goes
        to the next phase and moving back goes to the previous one, as before.
        '''
        for i, (ph, pg) in enumerate(steps):
            if ph == phase and (ph == UserPhase.ANNOTATION or pg == page):
                return i, i
        indices = [i for i, (ph, _) in enumerate(steps) if ph == phase]
        if indices:
            return indices[0], indices[-1]
        return None

    def _step_visible(self, user_state, step, answers) -> bool:
        from potato.server_utils.phase_flow import machine_skips_phase, page_visible
        phase, page = step
        if phase == UserPhase.ANNOTATION or page is None:
            return True
        if machine_skips_phase(self.config, user_state, phase, page):
            return False
        return page_visible(self.config, user_state, page, answers)

    def _next_flow_step(self, user_state):
        '''(phase, page, skipped) for the next visible step after the current one.'''
        from potato.server_utils.phase_flow import collect_flow_answers, has_flow_rules
        self._ensure_phase_caches()
        cur_phase, cur_page = user_state.get_current_phase_and_page()
        if cur_phase == UserPhase.DONE:
            return UserPhase.DONE, None, []

        steps = self._flow_steps(user_state)
        located = self._locate_step(steps, cur_phase, cur_page)
        start = 0 if located is None else located[1] + 1

        answers = (collect_flow_answers(self.config, user_state)
                   if has_flow_rules(self.config) else {})
        skipped = []
        for step in steps[start:]:
            if self._passed_before(user_state, step):
                continue  # not a show_when skip: they saw it before they came back
            if self._step_visible(user_state, step, answers):
                return step[0], step[1], skipped
            skipped.append(step)
        return UserPhase.DONE, None, skipped

    @staticmethod
    def _passed_before(user_state, step) -> bool:
        '''A post-study page the participant went through before they were
        sent back to annotating (rework, or items added later). It is not
        shown again; see server_utils/reentry.py.'''
        from potato.server_utils.reentry import passed_poststudy_page
        return passed_poststudy_page(user_state, step[0], step[1])

    def poststudy_pages_shown(self, user_state) -> list[str]:
        '''The post-study pages a participant at the end page went through:
        those its show_when rules leave visible to them.'''
        from potato.server_utils.phase_flow import collect_flow_answers, has_flow_rules
        self._ensure_phase_caches()
        answers = (collect_flow_answers(self.config, user_state)
                   if has_flow_rules(self.config) else {})
        return [page for phase, page in self._flow_steps(user_state)
                if phase == UserPhase.POSTSTUDY and page is not None
                and self._step_visible(user_state, (phase, page), answers)]

    def get_next_user_phase_page(self, user_id: str) -> tuple[UserPhase,str]:
        '''Returns the next page for the user, either in the current phase or
           a later one. Pages whose `show_when` does not hold are passed over.'''
        phase, page, _ = self._next_flow_step(self.get_user_state(user_id))
        return phase, page

    def get_prev_user_phase_page(self, user_id: str) -> tuple[UserPhase, str]:
        '''Returns the previous visible page for the user, either in the
           current phase or an earlier one. Hidden pages are passed over, so
           Previous never lands on a page the participant was never shown.'''
        from potato.server_utils.phase_flow import collect_flow_answers, has_flow_rules
        self._ensure_phase_caches()

        user_state = self.get_user_state(user_id)
        cur_phase, cur_page = user_state.get_current_phase_and_page()

        if cur_phase == UserPhase.LOGIN:
            return UserPhase.LOGIN, None

        # A screened-out participant stays out: Previous from the end of the
        # study must not walk them back to the pages they were excluded from.
        # The same for a failed training phase or an attention-check block.
        from potato.server_utils.item_access import excluded
        if cur_phase == UserPhase.DONE and excluded(user_state):
            return UserPhase.DONE, None

        steps = self._flow_steps(user_state)
        if cur_phase == UserPhase.DONE:
            end = len(steps)
        else:
            located = self._locate_step(steps, cur_phase, cur_page)
            if located is None:
                return cur_phase, cur_page
            end = located[0]

        answers = (collect_flow_answers(self.config, user_state)
                   if has_flow_rules(self.config) else {})
        for step in reversed(steps[:end]):
            if self._passed_before(user_state, step):
                continue
            if self._step_visible(user_state, step, answers):
                return step
        if cur_phase == UserPhase.DONE:
            return UserPhase.LOGIN, None
        return cur_phase, cur_page

    def can_user_go_back(self, user_id: str) -> bool:
        '''Returns True if the user has a previous page/phase to navigate to.

        For annotation phase users, this checks whether they are on the first
        instance AND whether phase back-navigation would be blocked.
        For non-annotation phase users, this checks whether retreat_phase
        would succeed.
        '''
        user_state = self.get_user_state(user_id)
        cur_phase, cur_page = user_state.get_current_phase_and_page()
        prev_phase, prev_page = self.get_prev_user_phase_page(user_id)

        # If prev == current, there's nowhere to go back to
        if prev_phase == cur_phase and prev_page == cur_page:
            # For annotation phase, user can still go back within instances
            if cur_phase == UserPhase.ANNOTATION:
                return user_state.get_current_instance_index() > 0
            return False

        # If going back would cross phases, check if that's allowed
        if prev_phase != cur_phase:
            if not self.config.get('allow_phase_back_navigation', False):
                # For annotation phase, user can still go back within instances
                if cur_phase == UserPhase.ANNOTATION:
                    return user_state.get_current_instance_index() > 0
                return False

        return True

    def get_user_ids(self) -> list[str]:
        '''Gets all user IDs from the user state manager'''
        return [user.user_id for user in self.get_all_users()]

    def get_user_count(self) -> int:
        '''Get the number of users in the user state manager'''
        return len(self.user_to_annotation_state)

    def is_consent_required(self) -> bool:
        return UserPhase.CONSENT in self.phase_type_to_name_to_page

    def is_instructions_required(self) -> bool:
        return UserPhase.INSTRUCTIONS in self.phase_type_to_name_to_page

    def is_prestudy_required(self) -> bool:
        return UserPhase.PRESTUDY in self.phase_type_to_name_to_page

    def is_training_required(self) -> bool:
        return UserPhase.TRAINING in self.phase_type_to_name_to_page

    def is_poststudy_required(self) -> bool:
        return UserPhase.POSTSTUDY in self.phase_type_to_name_to_page

    def save_user_state(self, user_state: UserState) -> None:
        '''Saves the user state for the given user ID.

        A username string is accepted and resolved, because callers reach for
        one: the MCP submit_annotation tool passed the name and got an
        AttributeError deep inside this method, which surfaced as a 500 on the
        one tool that records work.
        '''
        if isinstance(user_state, str):
            resolved = self.get_user_state(user_state)
            if resolved is None:
                raise KeyError(f"No such annotator: {user_state}")
            user_state = resolved
        # Figure out where this user's data would be stored on disk
        output_annotation_dir = self.config["output_annotation_dir"]
        username = user_state.get_user_id()

        # Refuses a name that would land outside the output directory or in
        # another user's directory (usernames.py).
        from potato.server_utils.usernames import user_dir as _user_dir
        user_dir = _user_dir(output_annotation_dir, username)

        # Save the user state
        user_state.save(user_dir)

        # Trigger auto-export if configured
        self._maybe_auto_export()

    def _maybe_auto_export(self):
        """Run auto-export if configured and enough time has passed since last export."""
        if not self._auto_export_formats:
            return

        import time
        now = time.time()
        if now - self._last_auto_export_time < self._auto_export_interval:
            return

        self._last_auto_export_time = now

        try:
            self._run_auto_export()
        except Exception as e:
            self.logger.error(f"Auto-export failed: {e}")

    def _run_auto_export(self):
        """Execute auto-export for all configured formats."""
        from potato.export.registry import export_registry
        from potato.export.base import ExportContext
        from potato.export.cli import load_annotations_from_output_dir, load_phase_responses_from_output_dir

        output_dir = self.config["output_annotation_dir"]
        schemas = self.config.get("annotation_schemes", [])
        annotations = load_annotations_from_output_dir(output_dir, schemas,
                                                       self.config)

        if not annotations:
            return

        # Server-side conditional-logic enforcement: when SurveyFlow questions
        # use display_logic, exclude answers to questions a participant never
        # saw (hidden by their own answers). Only engages when display_logic is
        # actually present, so exports are unchanged for everyone else. Opt out
        # with ``exclude_hidden_survey_answers: false``.
        surveyflow_schemes = self.config.get("_surveyflow_schemes") or []
        has_display_logic = any(
            isinstance(s, dict) and s.get("display_logic") for s in surveyflow_schemes
        )
        dl_schemes = (
            surveyflow_schemes
            if has_display_logic and self.config.get("exclude_hidden_survey_answers", True)
            else None
        )
        # Resolve any pre-#167 duplicates in survey answers so the export marks the
        # final answer rather than emitting two indistinguishable rows.
        from potato.export.single_select import single_select_schema_names
        ss_schemas = (single_select_schema_names(schemas)
                      | single_select_schema_names(surveyflow_schemes))
        phase_responses = (
            load_phase_responses_from_output_dir(
                output_dir, display_logic_schemes=dl_schemes,
                single_select_schemas=ss_schemas, config=self.config)
            if self.config.get("export_include_phase_data", False)
            else []
        )

        context = ExportContext(
            config=self.config,
            annotations=annotations,
            # The exporters read the items too: span text in csv/tsv/parquet,
            # items.parquet, the image and document formats. An empty dict
            # here left span text blank and items.parquet unwritten, unlike
            # the same format exported from the CLI.
            items=self._items_for_export(),
            schemas=schemas,
            output_dir=output_dir,
            phase_responses=phase_responses,
        )

        export_output_dir = os.path.join(output_dir, "exports")

        for fmt in self._auto_export_formats:
            if not export_registry.is_registered(fmt):
                self.logger.warning(f"Auto-export format '{fmt}' is not registered, skipping")
                continue

            try:
                fmt_output = os.path.join(export_output_dir, fmt)
                result = export_registry.export(fmt, context, fmt_output)
                if result.success:
                    self.logger.info(f"Auto-export to {fmt}: {result.files_written}")
                else:
                    self.logger.warning(f"Auto-export to {fmt} failed: {result.errors}")
            except Exception as e:
                self.logger.error(f"Auto-export to {fmt} error: {e}")

    def _items_for_export(self) -> dict:
        """``{instance_id: item data}`` for an export, from the live item
        store (so items loaded or ingested since start are included), or
        from the data files when there is no store yet."""
        try:
            from potato.item_state_management import get_item_state_manager
            ism = get_item_state_manager()
            # Copies: the live dicts are the items being served, and an
            # exporter that writes into one must not change them.
            return {str(iid): dict(item.get_data()) for iid, item in ism.iter_items()}
        except Exception:  # noqa: BLE001 - no item store: read the files
            pass
        try:
            from potato.export.cli import load_items_from_data_files
            config_dir = os.path.dirname(os.path.abspath(
                self.config.get("__config_file__") or self.config.get("config_file") or "."))
            return load_items_from_data_files(self.config, config_dir)
        except Exception:  # noqa: BLE001
            self.logger.debug("Auto-export: could not read the items", exc_info=True)
            return {}

    def load_user_state(self, user_dir: str) -> UserState:
        '''Loads the user state for the given user ID'''

        # Figure out where this user's data would be stored on disk
        output_annotation_dir = self.config["output_annotation_dir"]

        user_state = InMemoryUserState.load(user_dir)
        return self._register_loaded_state(user_state)

    def load_user_state_from_db(self, user_id: str) -> Optional[UserState]:
        '''Loads one annotator's state from the MySQL backend at boot.'''
        user_state = self._mysql_user_state_cls.load_from_db(user_id, self.db_manager)
        return self._register_loaded_state(user_state) if user_state is not None else None

    def _prepare_loaded_state(self, user_state: UserState) -> None:
        '''What every loaded state needs, whichever path loaded it.'''
        user_state.prune_missing_assigned_instances()
        self._apply_single_select_schemas(user_state)
        # Re-stamp on load in case the declaration changed since the state was
        # written. stamp_user_state keeps the original recorded_at when nothing
        # else moved, so the timestamp does not drift on every restart.
        from potato.annotator_origin import stamp_user_state
        stamp_user_state(user_state, self._machine_annotator_roster)

    def _register_loaded_state(self, user_state: UserState) -> UserState:
        self._prepare_loaded_state(user_state)

        if user_state.get_user_id() in self.user_to_annotation_state:
            logger.warning(f'User "{user_state.get_user_id()}" already exists in the user state manager, but is being overwritten by load_state()')

        self.user_to_annotation_state[user_state.get_user_id()] = user_state

        return user_state

    def clear(self):
        """Clear all user state (for testing/debugging)."""
        self._ensure_phase_caches()
        self.user_to_annotation_state.clear()
        self.task_assignment.clear()
        self.prolific_study = None
        self.phase_type_to_name_to_page.clear()
        self._configured_phase_sequence_cache = None
        self._configured_phase_index_cache = {}
        self._phase_page_order_cache.clear()
        self._phase_page_index_cache.clear()
        self.max_annotations_per_user = -1

        # Clear database if using it
        if self.use_database and self.db_manager:
            try:
                self.db_manager.drop_tables()
                self.db_manager.create_tables()
                logger.info("Cleared database tables")
            except Exception as e:
                logger.error(f"Failed to clear database: {e}")

        # Reload phases after clearing to ensure phase_type_to_name_to_page is repopulated
        from potato.flask_server import load_phase_data
        load_phase_data(self.config)


class UserState:
    """
    An interface class for maintaining state on which annotations users have completed.
    """

    def __init__(self, user_id: str):
        pass

    def advance_to_phase(self, phase: UserPhase, page: str) -> None:
        raise NotImplementedError()

    def assign_instance(self, item: Item) -> None:
        raise NotImplementedError()

    def assign_instance_at_index(self, item: Item, index: int) -> bool:
        """Insert an item at a specific position in the user's assignment
        ordering. Used by quality-control injection (attention checks, gold
        standards) to place an item right after the user's current cursor
        without going to the end of the queue.

        Returns False if the item was already assigned. Raises IndexError
        if index is outside [0, len(ordering)]."""
        raise NotImplementedError()

    def unassign_instance(self, instance_id: str) -> bool:
        raise NotImplementedError()

    def clear_instance_annotations(self, instance_id: str) -> None:
        raise NotImplementedError()

    def get_current_instance(self) -> Item:
        raise NotImplementedError()

    def get_labeled_instance_ids(self) -> set[str]:
        '''Returns the set of instances ids that this user has labeled'''
        raise NotImplementedError()

    def get_span_annotations(self):
        return self.span_annotations

    def resolve_prelabels(self, instance_id: str) -> None:
        '''Record that this annotator took over the item's span, link and
        event prelabels, so they are not offered again.'''
        resolved = getattr(self, 'prelabels_resolved_ids', None)
        if resolved is None:
            resolved = self.prelabels_resolved_ids = set()
        resolved.add(str(instance_id))

    def prelabels_resolved(self, instance_id: str) -> bool:
        '''Whether resolve_prelabels() was called for this item.'''
        return str(instance_id) in getattr(self, 'prelabels_resolved_ids', ())

    def get_current_instance_index(self) -> int:
        raise NotImplementedError()

    def get_user_id(self) -> str:
        '''Returns the user ID for this user'''
        raise NotImplementedError()

    def goto_prev_instance(self) -> None:
        raise NotImplementedError()

    def goto_next_instance(self) -> None:
        raise NotImplementedError()

    def go_to_index(self, instance_index: int) -> None:
        '''Moves the annotator's view to the instance at the specified index'''
        raise NotImplementedError()

    def get_all_annotations(self):
        """
        Returns all annotations (label and span) for all annotated instances
        """
        raise NotImplementedError()

    def get_label_annotations(self, instance_id):
        """
        Returns the label-based annotations for the instance.
        """
        raise NotImplementedError()

    def clear_schema_labels(self, instance_id: str, schema_name: str) -> int:
        """
        Removes every stored label belonging to ``schema_name``.

        Writes go to whichever container ``add_label_annotation`` would use: the
        instance's labels during the annotation phase, otherwise the current phase
        page's labels. This is what lets a single call cover annotation, consent,
        instructions, training, prestudy and poststudy alike (GH #167).

        Labels in ``schema_exclusivity.NON_EXCLUSIVE_LABEL_NAMES`` (notably
        ``free_response``) are preserved.

        Returns:
            The number of labels removed.
        """
        raise NotImplementedError()

    def get_span_annotations(self, instance_id):
        """
        Returns the span annotations for this instance.
        """
        raise NotImplementedError()

    def get_current_phase_and_page(self) -> tuple[UserPhase, str]:
        raise NotImplementedError()

    def get_annotation_count(self) -> int:
        raise NotImplementedError()

    def get_assigned_instance_count(self):
        raise NotImplementedError()

    def get_phase(self) -> UserPhase:
        return self.current_phase_and_page[0]

    def set_phase(self, phase: UserPhase) -> None:
        raise NotImplementedError()

    def move_to_next_phase(self) -> None:
        raise NotImplementedError()

    def set_max_assignments(self) -> None:
        raise NotImplementedError()

    def set_annotation(
        self, instance_id, schema_to_label_to_value, span_annotations, behavioral_data_dict
    ):
        """
        Based on a user's actions, updates the annotation for this particular instance.

        :span_annotations: a list of span annotations, which are each
          represented as dictionary objects/
        :return: True if setting these annotation values changes the previous
          annotation of this instance.
        """

        # Get whatever annotations were present for this instance, or, if the
        # item has not been annotated represent that with empty data structures
        # so we can keep track of whether the state changes
        old_annotation = defaultdict(dict)
        if instance_id in self.instance_id_to_label_to_value:
            old_annotation = self.instance_id_to_label_to_value[instance_id]

        old_span_annotations = []
        if instance_id in self.instance_id_to_span_to_value:
            old_span_annotations = self.instance_id_to_span_to_value[instance_id]

        # Avoid updating with no entries
        if len(schema_to_label_to_value) > 0:
            self.instance_id_to_label_to_value[instance_id] = schema_to_label_to_value
        # If the user didn't label anything (e.g. they unselected items), then
        # we delete the old annotation state
        elif instance_id in self.instance_id_to_label_to_value:
            del self.instance_id_to_label_to_value[instance_id]

        # Handle span annotations - only update if span_annotations is not None
        # This prevents deletion of existing spans during navigation when span_annotations is empty
        if span_annotations is not None:
            # Avoid updating with no entries
            if len(span_annotations) > 0:
                self.instance_id_to_span_to_value[instance_id] = span_annotations
            # If the user didn't label anything (e.g. they unselected items), then
            # we delete the old annotation state
            elif instance_id in self.instance_id_to_span_to_value:
                del self.instance_id_to_span_to_value[instance_id]
        # If span_annotations is None, preserve existing spans (this happens during navigation)

        # TODO: keep track of all the annotation behaviors instead of only
        # keeping the latest one each time when new annotation is updated,
        # we also update the behavioral_data_dict (currently done in the
        # update_annotation_state function)
        #
        # self.instance_id_to_behavioral_data[instance_id] = behavioral_data_dict

        return (
            old_annotation != schema_to_label_to_value or old_span_annotations != span_annotations
        )

    def update(self, annotation_order, annotated_instances):
        """
        Updates the entire state of annotations for this user by inserting
        all the data in annotated_instances into this user's state. Typically
        this data is loaded from a file

        NOTE: This is only used to update the entire list of annotations,
        normally when loading all the saved data

        :annotation_order: a list of string instance IDs in the order that this
        user should see those instances.
        :annotated_instances: a list of dictionary objects detailing the
        annotations on each item.
        """

        self.instance_id_to_label_to_value = {}
        for inst in annotated_instances:

            inst_id = inst["id"]
            label_annotations = inst["label_annotations"]
            span_annotations = inst["span_annotations"]

            self.instance_id_to_label_to_value[inst_id] = label_annotations
            self.instance_id_to_span_to_value[inst_id] = span_annotations

            behavior_dict = inst.get("behavioral_data", {})
            self.instance_id_to_behavioral_data[inst_id] = behavior_dict

            # TODO: move this code somewhere else so consent is organized
            # separately
            if re.search("consent", inst_id):
                consent_key = "I want to participate in this research and continue with the study."
                self.consent_agreed = False
                if label_annotations[consent_key].get("Yes") == "true":
                    self.consent_agreed = True

        self.instance_id_ordering = annotation_order
        self.instance_id_to_order = self.generate_id_order_mapping(self.instance_id_ordering)

        # Set the current item to be the one after the last thing that was
        # annotated
        # self.current_instance_index = min(len(self.instance_id_to_labeling),
        #                           len(self.instance_id_ordering)-1)

        annotated_set = set([it['id'] for it in annotated_instances])
        self.current_instance_index = self.instance_id_to_order[annotated_instances[-1]['id']]
        for in_id in self.instance_id_ordering:
            if in_id[-4:] == 'html':
                continue
            if in_id in annotated_set:
                self.current_instance_index = self.instance_id_to_order[in_id]
            else:
                break

    def reorder_remaining_instances(self, new_id_order, preserve_order):

        # Preserve the ordering the user has seen so far for data they've
        # annotated. This also includes items that *other* users have annotated
        # to ensure all items get the same number of annotations (otherwise
        # these items might get re-ordered farther away)
        new_order = [iid for iid in self.instance_id_ordering if iid in preserve_order]

        # Now add all the other IDs
        for iid in new_id_order:
            if iid not in self.instance_id_to_label_to_value:
                new_order.append(iid)

        assert len(new_order) == len(self.instance_id_ordering)

        # Update the user's state
        self.instance_id_ordering = new_order
        self.instance_id_to_order = self.generate_id_order_mapping(self.instance_id_ordering)

    def parse_time_string(self, time_string):
        """
        Parse the time string generated by front end,
        e.g., 'time_string': 'Time spent: 0d 0h 0m 5s '
        """
        time_dict = {}
        items = time_string.strip().split(" ")
        if len(items) != 6:
            return None
        time_dict["day"] = int(items[2][:-1])
        time_dict["hour"] = int(items[3][:-1])
        time_dict["minute"] = int(items[4][:-1])
        time_dict["second"] = int(items[5][:-1])
        time_dict["total_seconds"] = (
            time_dict["second"] + 60 * time_dict["minute"] + 3600 * time_dict["hour"]
        )

        return time_dict

    def total_working_time(self):
        """
        Calculate the amount of time a user have spend on annotation.

        Handles both legacy dict format (with time_string) and new BehavioralData objects.
        """
        from potato.interaction_tracking import BehavioralData

        total_working_seconds = 0
        for inst_id in self.instance_id_to_behavioral_data:
            bd = self.instance_id_to_behavioral_data[inst_id]

            # Handle BehavioralData objects (new format)
            if isinstance(bd, BehavioralData):
                total_working_seconds += bd.total_time_ms / 1000.0
            # Handle dict format (legacy)
            elif isinstance(bd, dict):
                time_string = bd.get("time_string")
                if time_string:
                    parsed = self.parse_time_string(time_string)
                    if parsed:
                        total_working_seconds += parsed["total_seconds"]

        if total_working_seconds < 60:
            total_working_time_str = str(int(total_working_seconds)) + " seconds"
        elif total_working_seconds < 3600:
            total_working_time_str = str(round(total_working_seconds / 60, 1)) + " minutes"
        else:
            total_working_time_str = str(round(total_working_seconds / 3600, 1)) + " hours"

        return (total_working_seconds, total_working_time_str)

    def generate_user_statistics(self):
        statistics = {
            "Annotated instances": self.get_annotation_count(),
            "Total working time": self.total_working_time()[1],
            "Average time on each instance": "N/A",
        }
        if statistics["Annotated instances"] != 0:
            statistics["Average time on each instance"] = "%s seconds" % str(
                round(self.total_working_time()[0] / statistics["Annotated instances"], 1)
            )
        return statistics

    def to_json(self):

        def pp_to_tuple(pp: tuple[UserPhase,str]) -> tuple[str,str]:
            return (str(pp[0]), pp[1])

        def label_to_dict(l: Label) -> dict[str,any]:
            return {
                "schema": l.get_schema(),
                "name": l.get_name()
            }

        def span_to_dict(s: SpanAnnotation) -> dict[str,any]:
            # Use SpanAnnotation.to_dict() as the single source of truth so this
            # stays in sync with to_span() below. Previously this duplicated only
            # schema/name/start/end/title and silently dropped target_field
            # (breaking multi-field span rendering across sessions),
            # id, kb_*, additional_parts and format_coords on every save->reload.
            return s.to_dict()

        def convert_label_dict(d: dict[Label, any]) -> list[tuple[dict[str], str]]:
            return [(label_to_dict(k), v) for k, v in d.items()]

        def convert_span_dict(d: dict[SpanAnnotation, any]) -> list[tuple[dict[str], str]]:
            return [(span_to_dict(k), v) for k, v in d.items()]

        # Do the easy cases first
        d = {
            'user_id': self.user_id,
            'instance_id_ordering': self.instance_id_ordering,
            'current_instance_index': self.current_instance_index,
            'current_phase_and_page': pp_to_tuple(self.current_phase_and_page),
            'completed_phase_and_pages':
                [ pp_to_tuple(pp) for pp in self.completed_phase_and_pages],
            'max_assignments': self.max_assignments,
        }
        # Serialize behavioral data (used for interaction tracking)
        d['instance_id_to_behavioral_data'] = {}
        for instance_id, bd in self.instance_id_to_behavioral_data.items():
            if hasattr(bd, 'to_dict'):
                d['instance_id_to_behavioral_data'][instance_id] = bd.to_dict()
            elif isinstance(bd, dict):
                d['instance_id_to_behavioral_data'][instance_id] = bd
            else:
                d['instance_id_to_behavioral_data'][instance_id] = {}
        d['instance_id_to_label_to_value'] = {k: convert_label_dict(v) for k,v in self.instance_id_to_label_to_value.items()}
        d['instance_id_to_span_to_value'] = {k: convert_span_dict(v) for k,v in self.instance_id_to_span_to_value.items()}
        d['phase_to_page_to_label_to_value'] = {str(k): {k2: convert_label_dict(v2) for k2, v2 in v.items()} for k, v in self.phase_to_page_to_label_to_value.items()}
        d['phase_to_page_to_span_to_value'] = {str(k): {k2: convert_span_dict(v2) for k2, v2 in v.items()} for k, v in self.phase_to_page_to_span_to_value.items()}

        # Save training state
        d['training_state'] = self.training_state.to_dict()

        # Save keyword highlight state for randomization consistency
        d['instance_id_to_keyword_highlight_state'] = self.instance_id_to_keyword_highlight_state

        # Which order each scheme's options were shown in. Persisted so that a
        # study can be corrected for position bias after the fact -- see
        # potato/server_utils/presentation_order.py.
        d['instance_id_to_presentation_order'] = self.instance_id_to_presentation_order

        # Schemes whose answer the annotator locked in, per instance
        # (lock_after_answer; potato/server_utils/answer_lock.py).
        d['instance_id_to_answer_locks'] = getattr(self, 'instance_id_to_answer_locks', {})

        # Which room produced each answer, if any. See
        # instance_id_to_room_provenance in __init__.
        d['instance_id_to_room_provenance'] = getattr(
            self, 'instance_id_to_room_provenance', {})
        # Who in a live collaborative session contributed to a team answer.
        d['instance_id_to_collab_provenance'] = getattr(
            self, 'instance_id_to_collab_provenance', {})
        # A person's review of a machine's answer, from the MCP review form.
        d['instance_id_to_review'] = getattr(self, 'instance_id_to_review', {})
        d['instance_id_to_rationale'] = getattr(self, 'instance_id_to_rationale', {})
        d['instance_id_to_imported'] = getattr(self, 'instance_id_to_imported', {})

        # Save crowdsourcing platform metadata (provider, study/session IDs)
        d['crowd_metadata'] = getattr(self, 'crowd_metadata', {})

        # Experiment-flow record, timed-trial records and prestudy status.
        d['flow_record'] = getattr(self, 'flow_record', {})
        d['instance_id_to_trial'] = getattr(self, 'instance_id_to_trial', {})
        # "Nothing to mark here" answers (schemas/nothing_option.py).
        d['instance_id_to_nothing'] = {
            iid: sorted(names) for iid, names in
            (getattr(self, 'instance_id_to_nothing', {}) or {}).items() if names}
        d['prestudy_passed'] = getattr(self, 'prestudy_passed', None)
        d['prelabels_resolved_ids'] = sorted(getattr(self, 'prelabels_resolved_ids', ()))

        # Whether this participant is a person, and if not, which machine.
        # Absent means human, so a state written before this field existed
        # loads as one. See potato/annotator_origin.py.
        d['origin'] = getattr(self, 'origin', {})

        return d

    def save(self, user_dir: str) -> None:
        '''Saves the user's state to disk using atomic write (temp file + rename).'''
        import tempfile

        # Convert the state to something JSON serializable
        user_state = self.to_json()

        # Ensure directory exists (use exist_ok to avoid race conditions)
        os.makedirs(user_dir, exist_ok=True)

        # Write atomically: write to temp file, then rename
        state_file = os.path.join(user_dir, 'user_state.json')

        # Create temp file in same directory to ensure atomic rename works
        fd, temp_path = tempfile.mkstemp(dir=user_dir, suffix='.tmp')
        try:
            with os.fdopen(fd, 'wt', encoding='utf-8') as outf:
                json.dump(user_state, outf, indent=2)
                outf.flush()
                os.fsync(outf.fileno())  # Ensure data is written to disk
            # Atomic rename (works on POSIX, best-effort on Windows)
            os.replace(temp_path, state_file)
        except Exception:
            # Clean up temp file if something went wrong
            if os.path.exists(temp_path):
                os.unlink(temp_path)
            raise

    @staticmethod
    def load(user_dir: str) -> UserState:
        '''Loads the user's state from disk'''
        state_file = os.path.join(user_dir, 'user_state.json')
        if not os.path.exists(state_file):
            raise ValueError(f'User state file not found for user in directory "{user_dir}"')

        with open(state_file, 'rt', encoding='utf-8') as f:
            j = json.load(f)

        def to_label(d: dict[str,str]) -> Label:
            return Label(d['schema'], d['name'])

        def to_span(d: dict[str,str]) -> SpanAnnotation:
            return SpanAnnotation(
                d['schema'], d['name'], d['title'], int(d['start']), int(d['end']),
                id=d.get('id'), target_field=d.get('target_field'),
                format_coords=d.get('format_coords'),
                additional_parts=d.get('additional_parts'),
                kb_id=d.get('kb_id'), kb_source=d.get('kb_source'),
                kb_label=d.get('kb_label'),
                attributes=d.get('attributes'),
            )

        def to_phase_and_page(t: tuple[str,str]) -> tuple[UserPhase,str]:
            return (UserPhase.fromstr(t[0]), t[1])

        # Read with .get() and the constructor's own defaults. These were
        # indexed directly, so a state file missing any one of them killed the
        # server at boot with a bare KeyError naming a dict key -- and the
        # writers are not all this class. `potato import --seed-user NAME`
        # writes only `user_id` and `instance_id_to_label_to_value`, so the
        # project it produces printed "Run it:" and then would not start;
        # state files written by older Potatoes are the same shape of problem.
        # An absent key means the user has done nothing yet, which is exactly
        # what a fresh UserState represents.
        user_state = InMemoryUserState(j['user_id'], j.get('max_assignments', -1))

        user_state.instance_id_ordering = j.get('instance_id_ordering', [])
        user_state.assigned_instance_ids = set(user_state.instance_id_ordering)
        user_state.current_instance_index = j.get('current_instance_index', 0)

        # Restore behavioral data (used for interaction tracking)
        from potato.interaction_tracking import BehavioralData
        behavioral_data = j.get('instance_id_to_behavioral_data', {})
        for instance_id, bd_dict in behavioral_data.items():
            if isinstance(bd_dict, dict):
                user_state.instance_id_to_behavioral_data[instance_id] = BehavioralData.from_dict(bd_dict)
            else:
                user_state.instance_id_to_behavioral_data[instance_id] = bd_dict

        for iid, l2v in j.get('instance_id_to_label_to_value', {}).items():
            user_state.instance_id_to_label_to_value[iid] = {to_label(k): v for k, v in l2v}

        for iid, s2v in j.get('instance_id_to_span_to_value', {}).items():
            user_state.instance_id_to_span_to_value[iid] = {to_span(k): v for k, v in s2v}

        for phase, p2l2lv in j.get('phase_to_page_to_label_to_value', {}).items():
            phase = UserPhase.fromstr(phase)
            for page, lv_list in p2l2lv.items():
                for lv in lv_list:
                    label = lv[0]
                    label = to_label(label)
                    value = lv[1]
                    user_state.phase_to_page_to_label_to_value[phase][page][label] = value

        for phase, p2s2v in j.get('phase_to_page_to_span_to_value', {}).items():
            phase = UserPhase.fromstr(phase)
            for page, sv_list in p2s2v.items():
                for sv in sv_list:
                    span = sv[0]
                    span = to_span(span)
                    value = sv[1]
                    user_state.phase_to_page_to_span_to_value[phase][page][span] = value

        # These require converting the dictionaries back to the original types.
        # Assigned only when present, so the constructor's own starting phase
        # stays authoritative for a state file that never recorded one.
        if 'current_phase_and_page' in j:
            user_state.current_phase_and_page = to_phase_and_page(
                j['current_phase_and_page'])
        if 'completed_phase_and_pages' in j:
            user_state.completed_phase_and_pages = [
                to_phase_and_page(pp) for pp in j['completed_phase_and_pages']
            ]

        # Restore training state if present
        if 'training_state' in j:
            user_state.training_state = TrainingState.from_dict(j['training_state'])

        # Restore category qualification data if present
        if 'qualified_categories' in j:
            user_state.qualified_categories = set(j['qualified_categories'])
        if 'category_qualification_scores' in j:
            user_state.category_qualification_scores = j['category_qualification_scores']

        # Restore keyword highlight state if present
        if 'instance_id_to_keyword_highlight_state' in j:
            user_state.instance_id_to_keyword_highlight_state = j['instance_id_to_keyword_highlight_state']
        if 'instance_id_to_presentation_order' in j:
            user_state.instance_id_to_presentation_order = j['instance_id_to_presentation_order']
        if 'instance_id_to_answer_locks' in j:
            user_state.instance_id_to_answer_locks = {
                str(k): [str(s) for s in v] for k, v in j['instance_id_to_answer_locks'].items()
                if isinstance(v, list)}
        if 'instance_id_to_room_provenance' in j:
            user_state.instance_id_to_room_provenance = j['instance_id_to_room_provenance']
        if 'instance_id_to_collab_provenance' in j:
            user_state.instance_id_to_collab_provenance = j['instance_id_to_collab_provenance']
        if 'instance_id_to_review' in j:
            user_state.instance_id_to_review = j['instance_id_to_review']
        if 'instance_id_to_rationale' in j:
            user_state.instance_id_to_rationale = j['instance_id_to_rationale']
        if 'instance_id_to_imported' in j:
            user_state.instance_id_to_imported = j['instance_id_to_imported']

        # Restore span link annotations if present
        if 'instance_id_to_link_to_value' in j:
            for instance_id, links_dict in j['instance_id_to_link_to_value'].items():
                user_state.instance_id_to_link_to_value[instance_id] = {
                    link_id: SpanLink.from_dict(link_data)
                    for link_id, link_data in links_dict.items()
                }

        # Restore event annotations if present
        if 'instance_id_to_event_to_value' in j:
            for instance_id, events_dict in j['instance_id_to_event_to_value'].items():
                user_state.instance_id_to_event_to_value[instance_id] = {
                    event_id: EventAnnotation.from_dict(event_data)
                    for event_id, event_data in events_dict.items()
                }

        # Restore crowdsourcing platform metadata if present
        user_state.crowd_metadata = j.get('crowd_metadata', {}) or {}

        # Absent in states written before experiment flow existed.
        user_state.flow_record = upgrade_flow_record(j.get('flow_record', {}) or {})
        user_state.instance_id_to_trial = j.get('instance_id_to_trial', {}) or {}
        user_state.instance_id_to_nothing = {
            str(iid): set(names) for iid, names in
            (j.get('instance_id_to_nothing') or {}).items() if names}
        user_state.prestudy_passed = j.get('prestudy_passed')
        user_state.prelabels_resolved_ids = set(j.get('prelabels_resolved_ids') or ())

        # Restore the rater's origin if present. An absent key is a person.
        user_state.origin = j.get('origin', {}) or {}

        return user_state

    def add_annotation(self, instance_id, annotation):
        """Add a label annotation for the given instance."""
        # Store the annotation as a dict under the instance_id
        self.instance_id_to_label_to_value[instance_id].update(annotation)

    # Annotation history implementation
    def add_annotation_action(self, action: AnnotationAction) -> None:
        """Add an annotation action to the history."""
        self.annotation_history.append(action)
        self.instance_action_history[action.instance_id].append(action)

        # Update performance metrics
        self._update_performance_metrics()

        # Update activity time
        self.last_activity_time = action.timestamp

    def _update_performance_metrics(self) -> None:
        """Update performance metrics based on recent actions."""
        if not self.annotation_history:
            return

        # Calculate metrics for last 100 actions (for performance)
        recent_actions = self.annotation_history[-100:]
        metrics = AnnotationHistoryManager.calculate_performance_metrics(recent_actions)

        self.performance_metrics.update(metrics)
        if self.annotation_history:
            self.performance_metrics['last_action_timestamp'] = self.annotation_history[-1].timestamp

    def get_annotation_history(self, instance_id: Optional[str] = None) -> List[AnnotationAction]:
        """Get annotation history, optionally filtered by instance."""
        if instance_id:
            return self.instance_action_history.get(instance_id, [])
        return self.annotation_history.copy()

    def get_recent_actions(self, minutes: int = 5) -> List[AnnotationAction]:
        """Get actions from the last N minutes."""
        cutoff_time = datetime.datetime.now() - datetime.timedelta(minutes=minutes)
        return [action for action in self.annotation_history if action.timestamp >= cutoff_time]

    def get_suspicious_activity(self) -> List[AnnotationAction]:
        """Identify potentially suspicious activity (very fast annotations)."""
        if not self.annotation_history:
            return []

        # Get last 50 actions for analysis
        recent_actions = self.annotation_history[-50:]
        suspicious_analysis = AnnotationHistoryManager.detect_suspicious_activity(recent_actions)
        return suspicious_analysis['suspicious_actions']

    def get_performance_metrics(self) -> Dict[str, Any]:
        """Get current performance metrics (JSON-safe).

        ``fastest_action_time_ms`` starts as ``float('inf')`` as a min() sentinel
        until the first action. Non-finite floats serialize to the non-standard
        JSON tokens ``Infinity``/``NaN``, which strict clients (e.g. requests'
        simplejson) reject — so coerce any non-finite value to None here. This
        matches the inf->None convention already used in admin.py.
        """
        import math
        metrics = self.performance_metrics.copy()
        for key, value in metrics.items():
            if isinstance(value, float) and not math.isfinite(value):
                metrics[key] = None
        return metrics

    def start_session(self, session_id: str) -> None:
        """Start a new annotation session."""
        self.session_start_time = datetime.datetime.now()
        self.current_session_id = session_id
        self.last_activity_time = self.session_start_time

    def end_session(self) -> None:
        """End the current annotation session."""
        self.session_start_time = None
        self.current_session_id = None

    # Training-related method implementations
    def get_training_state(self) -> TrainingState:
        """Get the current training state."""
        return self.training_state

    def update_training_answer(self, instance_id: str, annotations: Dict[str, Any]) -> None:
        """Record what the user answered for a training question.

        Answer *storage* is not done here — training answers arrive through the same
        /updateinstance autosave as every other phase, so they already sit in
        ``phase_to_page_to_label_to_value[TRAINING][page]`` keyed
        ``Label(schema, label)``. This only keeps a per-question copy for reporting.

        (It used to write ``Label(schema, schema)`` from raw form keys — a key shape
        unlike any other phase, which also meant a ``schema:::label`` form field was
        stored as a schema literally named that.)
        """
        record = self.training_state.completed_questions.setdefault(instance_id, {})
        record['answers'] = dict(annotations)

    def get_training_answers(self) -> Dict[str, Any]:
        """The current training page's answers, collapsed to ``{schema: value}``.

        Uses the shared collapse, so a multiselect compares as the list of selected
        labels and a radio's ``free_response`` companion does not displace the chosen
        option — the same semantics display logic and the exporter use.
        """
        from potato.server_utils.answer_collapse import collapse_answers

        container = self._label_container('__phase_page__', create=False) or {}

        by_schema: Dict[str, list] = {}
        for label, value in container.items():
            if isinstance(label, Label):
                by_schema.setdefault(label.get_schema(), []).append(
                    (label.get_name(), value))

        schema_types = {}
        try:
            from potato.server_utils.schema_exclusivity import resolve_annotation_type
            for schema in by_schema:
                schema_types[schema] = resolve_annotation_type(schema, self.user_id)
        except Exception:
            pass

        answers = collapse_answers(by_schema, schema_types=schema_types)
        # Spans are stored apart from labels, so they were never collected and
        # a span question could only be answered "Nothing to mark here".
        for schema, spans in self._phase_page_spans().items():
            answers.setdefault(schema, spans)
        return answers

    def _phase_page_spans(self) -> Dict[str, list]:
        """The current phase page's spans as ``{schema: [{label, start, end,
        field}]}``, for grading a training answer."""
        phase, page = self.current_phase_and_page
        store = (self.phase_to_page_to_span_to_value.get(phase) or {}).get(page) or {}
        out: Dict[str, list] = {}
        for span in store:
            try:
                start, end = int(span.start), int(span.end)
            except (TypeError, ValueError, AttributeError):
                continue
            out.setdefault(span.get_schema(), []).append({
                "label": span.get_name(), "start": start, "end": end,
                "field": getattr(span, "target_field", None) or "",
            })
        return out

    def clear_phase_page_annotations(self) -> int:
        """Drop every stored answer on the current phase page.

        Every training question shares one phase *page* key, so without this the next
        question inherits the previous one's answers and grades against them. Uses the
        non-creating container lookup so an untouched page is not materialised.
        """
        # "Nothing to mark here" ticks share the page key too
        # (schemas/nothing_option.py): the next question came up pre-ticked.
        page = self.get_current_phase_and_page()[1]
        removed = len(self.get_nothing_schemas(f"__phase_page__:{page}"))
        self.set_nothing_schemas(f"__phase_page__:{page}", ())
        # Spans too: the next question showed the last one's spans and graded
        # them as its own.
        phase = self.get_current_phase_and_page()[0]
        spans = (self.phase_to_page_to_span_to_value.get(phase) or {}).get(page)
        if spans:
            removed += len(spans)
            spans.clear()
        container = self._label_container('__phase_page__', create=False)
        if not container:
            return removed
        removed += len(container)
        container.clear()
        return removed

    def check_training_pass(self, instance_id: str, correct_answers: Dict[str, Any]) -> bool:
        """Grade the current training question against its gold answers."""
        from potato.server_utils.config_module import config
        from potato.server_utils.training_grading import check_training_answer, scheme_types

        user_annotations = self.get_training_answers()
        page = self.get_current_phase_and_page()[1]
        is_correct = check_training_answer(
            user_annotations, correct_answers,
            nothing=self.get_nothing_schemas(f"__phase_page__:{page}"),
            schema_types=scheme_types(config.get("annotation_schemes")))

        attempts = 1
        if instance_id in self.training_state.completed_questions:
            attempts = self.training_state.completed_questions[instance_id].get(
                'attempts', 0) + 1

        self.training_state.add_answer(instance_id, is_correct, attempts)
        return is_correct

    def get_current_training_instance(self) -> Optional[Item]:
        """Get the current training instance."""
        if not self.training_state.training_instances:
            return None

        current_index = self.training_state.get_current_question_index()
        if current_index >= len(self.training_state.training_instances):
            return None

        instance_id = self.training_state.training_instances[current_index]
        # Import here to avoid circular imports
        from potato.flask_server import get_training_instances
        training_items = get_training_instances()

        for item in training_items:
            if item.get_id() == instance_id:
                return item
        return None

    def advance_training_question(self) -> bool:
        """Advance to the next training question."""
        current_index = self.training_state.get_current_question_index()
        if current_index < len(self.training_state.training_instances) - 1:
            self.training_state.set_current_question_index(current_index + 1)
            return True
        return False

    def reset_training_state(self) -> None:
        """Reset the training state."""
        self.training_state = TrainingState()

    # =========================================================================
    # Category Qualification Methods
    # =========================================================================

    def add_qualified_category(self, category: str, score: float = 1.0) -> None:
        """
        Add a category that the user has qualified for.

        Args:
            category: The category name
            score: The qualification score (accuracy) for this category
        """
        self.qualified_categories.add(category)
        self.category_qualification_scores[category] = score

    def remove_qualified_category(self, category: str) -> None:
        """Remove a category from the user's qualifications."""
        self.qualified_categories.discard(category)
        self.category_qualification_scores.pop(category, None)

    def get_qualified_categories(self) -> Set[str]:
        """Get the set of categories the user has qualified for."""
        return self.qualified_categories.copy()

    def is_qualified_for_category(self, category: str) -> bool:
        """Check if the user is qualified for a specific category."""
        return category in self.qualified_categories

    def get_category_qualification_score(self, category: str) -> Optional[float]:
        """Get the qualification score for a specific category."""
        return self.category_qualification_scores.get(category)

    def get_all_category_qualification_scores(self) -> Dict[str, float]:
        """Get all category qualification scores."""
        return self.category_qualification_scores.copy()

    def calculate_and_set_qualifications(self, threshold: float = 0.7, min_questions: int = 1) -> List[str]:
        """
        Calculate qualifications from training state and update qualified_categories.

        This method reads the category scores from the training state, determines
        which categories the user qualifies for based on the threshold and minimum
        questions, and updates the qualified_categories set.

        Args:
            threshold: Minimum accuracy required to qualify (0.0 to 1.0)
            min_questions: Minimum number of questions answered in category

        Returns:
            List of newly qualified category names
        """
        newly_qualified = []
        training_state = self.get_training_state()

        for category, score in training_state.category_scores.items():
            total = score['total']
            correct = score['correct']

            if total >= min_questions:
                accuracy = correct / total if total > 0 else 0.0
                if accuracy >= threshold:
                    if category not in self.qualified_categories:
                        newly_qualified.append(category)
                    self.add_qualified_category(category, accuracy)

        return newly_qualified


class InMemoryUserState(UserState):

    def __init__(self, user_id: str, max_assignments: int = -1):

        self.user_id = user_id

        # This data struction records the specific ordering for which instances have been
        # labeled so that, should orderings differ between users, we can still determine
        # the previous and next instances if a user navigates back and forth.
        self.instance_id_ordering = []
        self.instance_id_to_order = {}
        self.instance_id_to_data = {}

        # Utilit data structure for O(1) look up of whether some ID is already in our ordering
        self.assigned_instance_ids = set()

        # This is the index in instance_id_ordering that the user is currently being shown.
        self.current_instance_index = -1

        # TODO: Put behavioral information of each instance with the labels
        # together however, that requires too many changes of the data structure
        # therefore, we contruct a separate dictionary to save all the
        # behavioral information (e.g. time, click, ..)
        self.instance_id_to_behavioral_data = defaultdict(dict)

        # The data structure to save the labels (e.g. multiselect, radio, text) that
        # a user labels for each instance.
        self.instance_id_to_label_to_value = defaultdict(dict)

        # Schema names that may hold at most one label (GH #167). Populated by
        # UserStateManager, the only place with access to the config. An empty default
        # means the invariant simply isn't enforced — which is what bare unit tests
        # that construct a UserState directly want, rather than a crash.
        self._single_select_schemas = frozenset()

        # For non-annotation data, we save the responses for each page in separate
        # dictionaries to keep the data organized and make state-tracking easier.
        self.phase_to_page_to_label_to_value = defaultdict(lambda: defaultdict(dict))

        # The data structure to save the span annotations that a user labels for each
        # instance. The key is the instance id and the value is a list of span
        # annotations
        self.instance_id_to_span_to_value = defaultdict(dict)

        # For non-annotation data, we save any span labels for each page in separate
        # dictionaries to keep the data organized and make state-tracking easier.
        self.phase_to_page_to_span_to_value = defaultdict(lambda: defaultdict(dict))

        # This keeps track of which page the user is on in the annotation process.
        # All users start at the LOGIN page.
        self.current_phase_and_page = (UserPhase.LOGIN, None)

        # This data structure keeps track of which phases and pages the user has completed
        # and shouldn't include the current phase (yet)
        self.completed_phase_and_pages = defaultdict(set)

        # How many items a user can be assigned
        self.max_assignments = max_assignments

        # Crowdsourcing platform metadata captured at arrival (provider name,
        # study/session IDs) so annotation output can be joined with the
        # platform's submission records.
        self.crowd_metadata = {}

        # Study-design record for experiment flow: the between-subjects
        # condition this participant was assigned, the page and question
        # orders they were shown, the pages a `show_when` skipped, a
        # screen-out, and a summary of each embedded jsPsych run. One place
        # so the participants export has a single source. See
        # potato/server_utils/phase_flow.py.
        self.flow_record = {}

        # Timed-trial records (trial_timing), keyed by instance id. Kept
        # beside the labels because a timed-out trial has no label at all.
        self.instance_id_to_trial = {}

        # "Nothing to mark here" answers (schemas/nothing_option.py): instance
        # id -> the schemes the annotator said have nothing to mark. Kept out
        # of the labels, whose readers would take it for a mark or a category.
        self.instance_id_to_nothing = {}

        # Prestudy pass/fail. None until something decides it (a screen-out
        # sets False). Read by get_prestudy_status().
        self.prestudy_passed = None

        # Items whose span, link and event prelabels this annotator has taken
        # over: they stored one, edited one, or moved on with them shown.
        # After that the prelabels are not offered again, so deleting every
        # predicted span records "nothing here" instead of bringing the
        # prediction back. See prelabels_resolved().
        self.prelabels_resolved_ids = set()

        # Whether this participant is a person, and if not, which machine and
        # which version of it. Empty means human. Stamped from the
        # machine_annotators roster by UserStateManager rather than by the
        # login routes, so a machine that authenticates the ordinary way is
        # still recorded as one. See potato/annotator_origin.py.
        self.origin = {}

        # Caches the ai hints
        self.ai_hints = defaultdict(dict)

        # New: Annotation history tracking
        self.annotation_history: List[AnnotationAction] = []
        self.instance_action_history: Dict[str, List[AnnotationAction]] = defaultdict(list)
        #: How many of annotation_history are already in annotation_history.jsonl.
        self._history_saved = 0
        self._history_lock = threading.Lock()

        # New: Session tracking
        self.session_start_time: Optional[datetime.datetime] = None
        self.last_activity_time: Optional[datetime.datetime] = None
        self.current_session_id: Optional[str] = None

        # New: Performance metrics
        self.performance_metrics: Dict[str, Any] = {
            'total_actions': 0,
            'average_action_time_ms': 0,
            'fastest_action_time_ms': float('inf'),
            'slowest_action_time_ms': 0,
            'actions_per_minute': 0,
            'last_action_timestamp': None
        }

        # New: Training state tracking
        self.training_state = TrainingState()

        # Category qualification tracking for category-based assignment
        self.qualified_categories: Set[str] = set()
        self.category_qualification_scores: Dict[str, float] = {}  # category -> accuracy score

        # ICL verification tracking - stores verification tasks assigned to this user
        # Maps instance_id -> schema_name for instances that are LLM verification tasks
        self.icl_verification_tasks: Dict[str, str] = {}

        # Keyword highlight state per instance for randomization consistency
        # Maps instance_id -> {highlights: [...], seed: int, settings: {...}}
        # This ensures the same user sees the same highlights for an instance across navigation
        self.instance_id_to_keyword_highlight_state: Dict[str, Dict[str, Any]] = {}

        # Which order each scheme's options were shown in, per instance.
        # Maps instance_id -> {scheme_name: [label names in shown order]}.
        #
        # Kept HERE rather than only on behavioural data because
        # `update_annotation_state` REPLACES instance_id_to_behavioral_data
        # wholesale on every save, so anything written there at render time is
        # destroyed by the first autosave. Same reason
        # instance_id_to_keyword_highlight_state exists, and it is merged into
        # the behavioural record on save by the same code path.
        self.instance_id_to_presentation_order: Dict[str, Dict[str, list]] = {}

        # instance_id -> [scheme names] the annotator locked in
        # (lock_after_answer). Kept off the annotation store so a lock is not
        # mistaken for a label in exports and agreement.
        self.instance_id_to_answer_locks: Dict[str, List[str]] = {}

        # Which multiplayer room an answer was produced in, per instance.
        # Maps instance_id -> {scheme_name: {room_id, room_type, role, vote,
        # initial_vote, changed_after_reveal, n_voters, recorded_at}}.
        #
        # A room vote is written straight into the annotation store by
        # rooms/manager.py, so once exported it is indistinguishable from an
        # independent judgement -- which is the one fact that decides whether
        # the agreement number computed over it means anything. Kept here
        # rather than only on behavioural data for the same reason
        # instance_id_to_presentation_order is: `update_annotation_state`
        # replaces instance_id_to_behavioral_data wholesale on every save.
        self.instance_id_to_room_provenance: Dict[str, Dict[str, Any]] = {}
        # instance_id -> {session_id, team_id, contributors: {user: n_changes},
        # last_change_at}: set on a team user's answers by potato/collab.
        self.instance_id_to_collab_provenance: Dict[str, Dict[str, Any]] = {}

        # Span link annotations - stores relationships between spans
        # Maps instance_id -> {link_id -> SpanLink}
        self.instance_id_to_link_to_value: Dict[str, Dict[str, SpanLink]] = defaultdict(dict)

        # Event annotations - stores N-ary event structures with triggers and arguments
        # Maps instance_id -> {event_id -> EventAnnotation}
        self.instance_id_to_event_to_value: Dict[str, Dict[str, EventAnnotation]] = defaultdict(dict)

    def hint_exists(self, instance_id: str) -> bool:
        return instance_id in self.ai_hints

    def get_hint(self, instance_id: str) -> str:
        return self.ai_hints.get(instance_id)

    def cache_hint(self, instance_id: str, hint: str) -> None:
        self.ai_hints[instance_id] = hint

    def get_keyword_highlight_state(self, instance_id: str) -> Optional[Dict[str, Any]]:
        """Get cached keyword highlight state for an instance.

        Returns the stored randomization state for keyword highlights, or None
        if no state has been cached yet for this instance.

        Args:
            instance_id: The instance ID to get state for

        Returns:
            Dict with 'highlights', 'seed', 'settings' keys, or None
        """
        return self.instance_id_to_keyword_highlight_state.get(instance_id)

    def set_keyword_highlight_state(self, instance_id: str, state: Dict[str, Any]) -> None:
        """Cache keyword highlight state for an instance.

        Stores the randomization state so that the same highlights are shown
        when the user returns to this instance.

        Args:
            instance_id: The instance ID to cache state for
            state: Dict with 'highlights', 'seed', 'settings' keys
        """
        self.instance_id_to_keyword_highlight_state[instance_id] = state

    def get_answer_locks(self, instance_id: str) -> List[str]:
        """The schemes whose answer this annotator locked in on the instance."""
        return list(self.instance_id_to_answer_locks.get(instance_id, []))

    def add_answer_lock(self, instance_id: str, schema_name: str) -> None:
        """Lock a scheme's answer on the instance. A lock is never removed."""
        locks = self.instance_id_to_answer_locks.setdefault(instance_id, [])
        if schema_name not in locks:
            locks.append(schema_name)

    def get_presentation_order(self, instance_id: str) -> Dict[str, Any]:
        """The order each scheme's options were shown in on this instance."""
        return self.instance_id_to_presentation_order.get(instance_id, {})

    def record_presentation_order(self, instance_id: str,
                                  orders: Dict[str, Any]) -> None:
        """
        Record the shown order for schemes that do not already have one.

        Never overwrites. The first render is what the annotator answered
        against; a later re-render -- after an admin edits the config, say --
        must not rewrite history and make a stored answer look as though it
        was given under an arrangement nobody ever saw.
        """
        if not orders:
            return
        stored = self.instance_id_to_presentation_order.setdefault(instance_id, {})
        for scheme_name, order in orders.items():
            stored.setdefault(scheme_name, list(order))

    def get_room_provenance(self, instance_id: str) -> Dict[str, Any]:
        """Which room, if any, produced this user's answers on this instance."""
        return self.instance_id_to_room_provenance.get(instance_id, {})

    def record_collab_contribution(self, instance_id: str, session_id: str,
                                   team_id: str, username: str, at: float) -> None:
        """Count one change by ``username`` to this team answer.

        A team answer is a group product: the export names who shaped it, so
        an agreement statistic over it is read as one team, not N people.
        """
        if not hasattr(self, "instance_id_to_collab_provenance"):
            self.instance_id_to_collab_provenance = {}
        record = self.instance_id_to_collab_provenance.setdefault(instance_id, {
            "session_id": session_id, "team_id": team_id, "contributors": {}})
        record["contributors"][username] = record["contributors"].get(username, 0) + 1
        record["last_change_at"] = at

    def record_room_provenance(self, instance_id: str, scheme_name: str,
                               record: Dict[str, Any]) -> None:
        """Note that a room session produced this user's answer.

        The latest record for a scheme wins. A room can revisit an item and a
        member can change their vote after the reveal, and the answer that ends
        up in the export is the last one written, so the provenance beside it
        has to be the last one too.
        """
        if not scheme_name or not record:
            return
        stored = self.instance_id_to_room_provenance.setdefault(instance_id, {})
        stored[scheme_name] = dict(record)

    def add_new_assigned_data(self, new_assigned_data):
        """
        Add new assigned data to the user state
        """
        for key in new_assigned_data:
            self.instance_id_to_data[key] = new_assigned_data[key]
            self.instance_id_to_order[key] = len(self.instance_id_ordering)
            self.instance_id_ordering.append(key)

    def advance_to_phase(self, phase: UserPhase, page: str) -> None:
        # print('advancing to', phase, page)
        self.current_phase_and_page = (phase, page)

    def assign_instance(self, item: Item) -> None:
        ''' Assigns an instance to the user for annotation'''

        # check that the item has not already been assigned to the user
        if item.get_id() in self.assigned_instance_ids:
            return
        #print('Assigned %s to %s' % (item.get_id(), self.instance_id_ordering   ))
        item_id = item.get_id()
        self.instance_id_to_order[item_id] = len(self.instance_id_ordering)
        self.instance_id_ordering.append(item_id)
        self.assigned_instance_ids.add(item_id)
        # If this is the first assigned instance, set the current instance to be the first one
        if self.current_instance_index == -1:
            self.current_instance_index = 0

    def assign_instance_at_index(self, item: Item, index: int) -> bool:
        """Insert ``item`` at ``index`` in the user's assignment ordering."""
        item_id = item.get_id()
        if item_id in self.assigned_instance_ids:
            return False
        if index < 0 or index > len(self.instance_id_ordering):
            raise IndexError(
                f"assign_instance_at_index: index {index} out of range "
                f"[0, {len(self.instance_id_ordering)}]"
            )
        self.instance_id_ordering.insert(index, item_id)
        self.assigned_instance_ids.add(item_id)
        self.instance_id_to_order = self.generate_id_order_mapping(self.instance_id_ordering)
        if self.current_instance_index == -1:
            self.current_instance_index = 0
        elif self.current_instance_index >= index:
            self.current_instance_index += 1
        return True

    def unassign_instance(self, instance_id: str) -> bool:
        """Remove an uncompleted assignment from this user."""
        if instance_id not in self.assigned_instance_ids and instance_id not in self.instance_id_ordering:
            return False

        old_index = self.current_instance_index
        try:
            removed_index = self.instance_id_ordering.index(instance_id)
        except ValueError:
            removed_index = None

        self.assigned_instance_ids.discard(instance_id)
        self.instance_id_ordering = [
            iid for iid in self.instance_id_ordering if iid != instance_id
        ]
        self.instance_id_to_order = self.generate_id_order_mapping(self.instance_id_ordering)

        if not self.instance_id_ordering:
            self.current_instance_index = -1
        elif removed_index is None:
            self.current_instance_index = min(max(old_index, 0), len(self.instance_id_ordering) - 1)
        elif old_index > removed_index:
            self.current_instance_index = max(0, old_index - 1)
        elif old_index == removed_index:
            self.current_instance_index = min(removed_index, len(self.instance_id_ordering) - 1)
        else:
            self.current_instance_index = min(old_index, len(self.instance_id_ordering) - 1)

        return True

    def get_current_phase_and_page(self) -> tuple[UserPhase, str]:
        return self.current_phase_and_page

    def set_current_phase_and_page(self, phase_and_page: tuple[UserPhase, str]) -> None:
        #print('set phase to', phase_and_page)
        self.current_phase_and_page = phase_and_page

    def get_current_instance(self) -> Item:
        if self.current_instance_index < 0:
            return None

        if self.current_instance_index >= len(self.instance_id_ordering):
            return None
        inst_id = self.instance_id_ordering[self.current_instance_index]
        ism = get_item_state_manager()
        if not ism.has_item(inst_id):
            # Item may be a dynamically injected QC item that wasn't
            # rehydrated after restart. Skip it gracefully.
            logger.warning(f"Instance '{inst_id}' in user ordering but not in item manager, skipping")
            return None
        return ism.get_item(inst_id)

    def get_current_instance_id(self) -> str:
        '''Returns the ID of the instance that the user is currently annotating'''
        instance = self.get_current_instance()
        return instance.get_id() if instance else None

    def get_labels(self) -> dict[str, dict[str, str]]:
        return self.labels

    def get_span_annotations(self):
        return self.span_annotations

    def _label_container(self, instance_id: str, create: bool = True):
        '''The dict that labels for this instance/page live in.

        Annotation-phase writes are keyed by instance; every other phase (consent,
        instructions, training, prestudy, poststudy) is keyed by phase+page. Both
        add_label_annotation and clear_schema_labels must agree on this, or a clear
        silently targets the wrong container — the second half of GH #167.

        Both backing stores are defaultdicts, so read-only callers must pass
        create=False; otherwise merely *looking* for stale labels would materialise an
        empty entry and make an untouched instance look annotated to the exporter.
        Returns None when create=False and nothing is stored yet.
        '''
        if self.current_phase_and_page[0] == UserPhase.ANNOTATION:
            if not create and instance_id not in self.instance_id_to_label_to_value:
                return None
            return self.instance_id_to_label_to_value[instance_id]
        phase, page = self.current_phase_and_page
        if not create:
            pages = self.phase_to_page_to_label_to_value.get(phase)
            if pages is None or page not in pages:
                return None
            return pages[page]
        return self.phase_to_page_to_label_to_value[phase][page]

    def add_label_annotation(self, instance_id: str, label: Label, value: any) -> None:
        container = self._label_container(instance_id)

        # Single-select invariant. A radio/likert/confidence schema renders one input
        # per option, each with its own label_name, so writing a changed answer would
        # otherwise leave the previous option sitting beside it (GH #167). Enforced
        # here rather than only in the routes so that every write path — including
        # /submit_annotation and the legacy /updateinstance format — is covered.
        schema_name = label.get_schema()
        # A falsy value is a "not selected" marker, not an answer. The legacy v1
        # template posts the whole fieldset as {name: <bool>} pairs, so letting an
        # unselected option evict the selected one would destroy the annotation.
        _is_selection = value is not None and value is not False and value != ""
        if _is_selection and schema_name in getattr(self, '_single_select_schemas', frozenset()):
            from potato.server_utils.schema_exclusivity import is_exempt_label
            if not is_exempt_label(label.get_name()):
                for stale in [
                    lbl for lbl in container
                    if isinstance(lbl, Label)
                    and lbl.get_schema() == schema_name
                    and lbl != label
                    and not is_exempt_label(lbl.get_name())
                ]:
                    logger.warning(
                        "Superseding single-select annotation %s:%s=%r with %s:%s=%r "
                        "for user %s (%s)",
                        schema_name, stale.get_name(), container[stale],
                        schema_name, label.get_name(), value,
                        self.user_id, instance_id,
                    )
                    del container[stale]

        container[label] = value

    def clear_schema_labels(self, instance_id: str, schema_name: str) -> int:
        '''Removes every stored label for a schema. See UserState.clear_schema_labels.'''
        from potato.server_utils.schema_exclusivity import is_exempt_label

        container = self._label_container(instance_id, create=False)
        if not container:
            return 0
        stale = [
            lbl for lbl in container
            if isinstance(lbl, Label)
            and lbl.get_schema() == schema_name
            and not is_exempt_label(lbl.get_name())
        ]
        for lbl in stale:
            del container[lbl]
        self._drop_empty_label_container(instance_id)
        return len(stale)

    def remove_label_annotation(self, instance_id: str, label: "Label") -> bool:
        """Remove one stored label, as a cleared text box or number asks.
        Returns whether there was one."""
        container = self._label_container(instance_id, create=False)
        if not container or label not in container:
            return False
        del container[label]
        self._drop_empty_label_container(instance_id)
        return True

    def _drop_empty_label_container(self, instance_id: str) -> None:
        # An empty dict still makes has_annotated() true, so an item whose
        # answers were all cleared kept counting as done.
        if (self.current_phase_and_page[0] == UserPhase.ANNOTATION
                and not self.instance_id_to_label_to_value.get(instance_id, True)):
            del self.instance_id_to_label_to_value[instance_id]

    def add_span_annotation(self, instance_id: str, label: SpanAnnotation, value: any,
                            attributes: Optional[dict] = None) -> None:
        '''Adds a set of span annotations to the instance or if the user is not
           in the annotation phase, to the page associated with the current phase

           ``attributes``: when given, the span's attribute values afterwards
           (``{}`` clears them); when None, whatever the span already had is
           kept. They are written onto the STORED key. ``store[span] = value``
           keeps the key object that was already there when an equal one
           exists, and attributes are not part of a span's equality, so a new
           key's attributes would otherwise be dropped on every edit.'''

        if self.current_phase_and_page[0] == UserPhase.ANNOTATION:
            # Ensure the instance_id exists in the dictionary
            if instance_id not in self.instance_id_to_span_to_value:
                self.instance_id_to_span_to_value[instance_id] = {}

            store = self.instance_id_to_span_to_value[instance_id]
        else:
            # Handle non-annotation phase storage
            phase = self.current_phase_and_page[0]
            page = self.current_phase_and_page[1]

            if phase not in self.phase_to_page_to_span_to_value:
                self.phase_to_page_to_span_to_value[phase] = {}
            if page not in self.phase_to_page_to_span_to_value[phase]:
                self.phase_to_page_to_span_to_value[phase][page] = {}

            store = self.phase_to_page_to_span_to_value[phase][page]

        store[label] = value
        if attributes is not None:
            stored = next((key for key in store if key == label), label)
            stored.set_attributes(attributes)

    # =========================================================================
    # Span Link Annotation Methods
    # =========================================================================

    def add_link_annotation(self, instance_id: str, link: SpanLink) -> None:
        """
        Add a link annotation connecting multiple spans.

        Args:
            instance_id: The instance ID the link belongs to
            link: The SpanLink object representing the relationship
        """
        if instance_id not in self.instance_id_to_link_to_value:
            self.instance_id_to_link_to_value[instance_id] = {}

        self.instance_id_to_link_to_value[instance_id][link.get_id()] = link

    def get_link_annotations(self, instance_id: str) -> Dict[str, SpanLink]:
        """
        Get all link annotations for an instance.

        Args:
            instance_id: The instance ID to get links for

        Returns:
            Dictionary mapping link_id -> SpanLink
        """
        return self.instance_id_to_link_to_value.get(instance_id, {})

    def get_link_annotation(self, instance_id: str, link_id: str) -> Optional[SpanLink]:
        """
        Get a specific link annotation by ID.

        Args:
            instance_id: The instance ID
            link_id: The link ID to retrieve

        Returns:
            SpanLink if found, None otherwise
        """
        links = self.instance_id_to_link_to_value.get(instance_id, {})
        return links.get(link_id)

    def remove_link_annotation(self, instance_id: str, link_id: str) -> bool:
        """
        Remove a link annotation.

        Args:
            instance_id: The instance ID
            link_id: The link ID to remove

        Returns:
            True if the link was removed, False if not found
        """
        if instance_id in self.instance_id_to_link_to_value:
            if link_id in self.instance_id_to_link_to_value[instance_id]:
                del self.instance_id_to_link_to_value[instance_id][link_id]
                return True
        return False

    def get_links_for_span(self, instance_id: str, span_id: str) -> List[SpanLink]:
        """
        Get all links that include a specific span.

        Args:
            instance_id: The instance ID
            span_id: The span ID to find links for

        Returns:
            List of SpanLink objects that include the given span
        """
        result = []
        links = self.instance_id_to_link_to_value.get(instance_id, {})
        for link in links.values():
            if span_id in link.get_span_ids():
                result.append(link)
        return result

    def clear_link_annotations(self, instance_id: str) -> None:
        """
        Clear all link annotations for an instance.

        Args:
            instance_id: The instance ID to clear links for
        """
        if instance_id in self.instance_id_to_link_to_value:
            self.instance_id_to_link_to_value[instance_id] = {}

    # =========================================================================
    # Event Annotation Methods
    # =========================================================================

    def add_event_annotation(self, instance_id: str, event: EventAnnotation) -> None:
        """
        Add an event annotation.

        Args:
            instance_id: The instance ID the event belongs to
            event: The EventAnnotation object
        """
        if instance_id not in self.instance_id_to_event_to_value:
            self.instance_id_to_event_to_value[instance_id] = {}

        self.instance_id_to_event_to_value[instance_id][event.get_id()] = event

    def get_event_annotations(self, instance_id: str) -> Dict[str, EventAnnotation]:
        """
        Get all event annotations for an instance.

        Args:
            instance_id: The instance ID to get events for

        Returns:
            Dictionary mapping event_id -> EventAnnotation
        """
        return self.instance_id_to_event_to_value.get(instance_id, {})

    def get_event_annotation(self, instance_id: str, event_id: str) -> Optional[EventAnnotation]:
        """
        Get a specific event annotation by ID.

        Args:
            instance_id: The instance ID
            event_id: The event ID to retrieve

        Returns:
            EventAnnotation if found, None otherwise
        """
        events = self.instance_id_to_event_to_value.get(instance_id, {})
        return events.get(event_id)

    def remove_event_annotation(self, instance_id: str, event_id: str) -> bool:
        """
        Remove an event annotation.

        Args:
            instance_id: The instance ID
            event_id: The event ID to remove

        Returns:
            True if the event was removed, False if not found
        """
        if instance_id in self.instance_id_to_event_to_value:
            if event_id in self.instance_id_to_event_to_value[instance_id]:
                del self.instance_id_to_event_to_value[instance_id][event_id]
                return True
        return False

    def get_events_for_span(self, instance_id: str, span_id: str) -> List[EventAnnotation]:
        """
        Get all events that include a specific span (as trigger or argument).

        Args:
            instance_id: The instance ID
            span_id: The span ID to find events for

        Returns:
            List of EventAnnotation objects that include the given span
        """
        result = []
        events = self.instance_id_to_event_to_value.get(instance_id, {})
        for event in events.values():
            if span_id in event.get_all_span_ids():
                result.append(event)
        return result

    def clear_event_annotations(self, instance_id: str) -> None:
        """
        Clear all event annotations for an instance.

        Args:
            instance_id: The instance ID to clear events for
        """
        if instance_id in self.instance_id_to_event_to_value:
            self.instance_id_to_event_to_value[instance_id] = {}

    def get_current_instance_index(self):
        '''Returns the index of the item the user is annotating within the list of items
           that the user has currently been assigned to annotate'''

        #print('GET current_instance_index ->', self.current_instance_index)
        return self.current_instance_index

    def go_back(self) -> bool:
        '''Moves the user back to the previous instance and returns True if successful'''
        if self.current_instance_index > 0:
            self.current_instance_index -= 1
            return True
        return False
        #print('GO BACK current_instance_index ->', self.current_instance_index)

    def is_at_end_index(self) -> bool:

        # TODO: Rename this function to be something more descriptive
        return self.current_instance_index == len(self.instance_id_ordering) - 1

    def go_forward(self) -> bool:
        '''Moves the user forward to the next instance and returns True if successful'''
        #print('GO FORWARD current_instance_index ->', self.current_instance_index)
        #print('GO FORWARD instance_id_ordering ->', self.instance_id_ordering)

        # DEBUG: Add detailed logging

        if self.current_instance_index < len(self.instance_id_ordering) - 1:
            self.current_instance_index += 1
            return True
        else:
            return False

    def get_current_phase_and_page(self) -> tuple[UserPhase, str]:
        '''Returns the current phase and page that the user is on'''
        return self.current_phase_and_page

    def go_to_index(self, instance_index: int) -> None:
        '''Moves the annotator's view to the instance at the specified index'''
        if instance_index < len(self.instance_id_ordering) and instance_index >= 0:
            self.current_instance_index = instance_index

    def get_all_annotations(self) -> dict[Item, list[SpanAnnotation|Label]]:
        """
        Returns all annotations (label, span, link, and event) for all annotated instances
        """
        labeled = set(self.instance_id_to_label_to_value.keys()) | set(
            self.instance_id_to_span_to_value.keys()
        ) | set(
            self.instance_id_to_link_to_value.keys()
        ) | set(
            self.instance_id_to_event_to_value.keys()
        )

        anns = {}
        for iid in labeled:
            labels = {}
            if iid in self.instance_id_to_label_to_value:
                labels = self.instance_id_to_label_to_value[iid]
            spans = {}
            if iid in self.instance_id_to_span_to_value:
                spans = self.instance_id_to_span_to_value[iid]
            links = {}
            if iid in self.instance_id_to_link_to_value:
                links = self.instance_id_to_link_to_value[iid]
            events = {}
            if iid in self.instance_id_to_event_to_value:
                events = self.instance_id_to_event_to_value[iid]

            anns[iid] = {"labels": labels, "spans": spans, "links": links, "events": events}

        return anns

    def get_label_annotations(self, instance_id) -> dict[str,list[Label]]:
        """
        Returns a mapping from each schema to the label-based annotations for the instance.
        """
        # print('get_labels ->', self.instance_id_to_label_to_value)
        if instance_id not in self.instance_id_to_label_to_value:
            return {}
        # NB: Should this be a view/copy?
        return self.instance_id_to_label_to_value[instance_id]

    def get_span_annotations(self, instance_id) -> dict[SpanAnnotation, any]:
        """
        Returns the item's spans as a flat ``{SpanAnnotation: value}`` across
        every span scheme. Filter on ``span.get_schema()`` for one scheme.
        """
        if instance_id not in self.instance_id_to_span_to_value:
            return {}

        return self.instance_id_to_span_to_value[instance_id]

    def get_user_id(self) -> str:
        '''Returns the user ID for this user'''
        return self.user_id

    def get_annotated_instance_ids(self) -> set[str]:
        return set(self.instance_id_to_label_to_value.keys()) \
                    | set(self.instance_id_to_span_to_value.keys()) \
                    | set(self.instance_id_to_link_to_value.keys()) \
                    | set(self.instance_id_to_event_to_value.keys()) \
                    | self._nothing_instance_ids() \
                    | self._timed_out_instance_ids()

    def get_labeled_instance_ids(self) -> set[str]:
        """Items this user left an answer on, not counting timed-out trials.

        `get_annotated_instance_ids` answers "is this user done with the
        item", which a timed-out trial is. This answers "did the item get an
        annotation", which is what the item side counts toward
        `max_annotations_per_item`: a participant who lets every trial run out
        must not use up the items for everyone else.
        """
        return set(self.instance_id_to_label_to_value.keys()) \
                    | set(self.instance_id_to_span_to_value.keys()) \
                    | set(self.instance_id_to_link_to_value.keys()) \
                    | set(self.instance_id_to_event_to_value.keys()) \
                    | self._nothing_instance_ids()

    def has_labeled(self, instance_id: str) -> bool:
        """See get_labeled_instance_ids."""
        return instance_id in self.instance_id_to_label_to_value \
            or instance_id in self.instance_id_to_span_to_value \
            or instance_id in self.instance_id_to_link_to_value \
            or instance_id in self.instance_id_to_event_to_value \
            or instance_id in self._nothing_instance_ids()

    def _nothing_instance_ids(self) -> set[str]:
        """Items where the annotator said a scheme has nothing to mark.

        That is an answer, with no label behind it (schemas/nothing_option.py).
        """
        # Phase pages keep theirs under "__phase_page__:<page>"; not items.
        return {iid for iid, names in
                (getattr(self, 'instance_id_to_nothing', None) or {}).items()
                if names and not str(iid).startswith("__phase_page__")}

    def get_nothing_schemas(self, instance_id: str) -> set[str]:
        """The schemes the annotator marked "nothing here" on this item."""
        return set((getattr(self, 'instance_id_to_nothing', None) or {})
                   .get(str(instance_id)) or ())

    def set_nothing_schemas(self, instance_id: str, schemas) -> None:
        """Replace this item's "nothing here" schemes (empty clears them)."""
        if not isinstance(getattr(self, 'instance_id_to_nothing', None), dict):
            self.instance_id_to_nothing = {}
        names = {str(n) for n in (schemas or ()) if n}
        if names:
            self.instance_id_to_nothing[str(instance_id)] = names
        else:
            self.instance_id_to_nothing.pop(str(instance_id), None)

    def _timed_out_instance_ids(self) -> set[str]:
        """Items whose timed trial ran out with no answer (trial_timing).

        Such an item has no label, and without this it would count as never
        done: the progress counter would stall and the annotator would never
        reach the end of the task. Empty unless trial_timing is on.
        """
        trials = getattr(self, 'instance_id_to_trial', None)
        if not trials:
            return set()
        from potato.trial_timing import excuses_required_answer
        return {iid for iid, rec in trials.items() if excuses_required_answer(rec)}

    def get_annotation_count(self) -> int:
        '''Returns the total number of instances annotated by this user.'''
        return len(self.get_annotated_instance_ids())

    def get_assigned_instance_count(self):
        #print('instance_id_ordering ->', self.instance_id_ordering)
        return len(self.instance_id_ordering)

    def get_assigned_instance_ids(self) -> set[str]:
        """Returns the set of assigned instance IDs"""
        return self.assigned_instance_ids.copy()

    def set_prestudy_status(self, whether_passed):
        if self.prestudy_passed is not None:
            return False
        self.prestudy_passed = whether_passed
        return True

    def get_prestudy_status(self):
        """
        Check if the user has passed the prestudy test.
        """
        return self.prestudy_passed

    def get_consent_status(self):
        """
        Check if the user has agreed to participate this study.
        """
        return self.consent_agreed

    def has_assignments(self) -> bool:
        """Returns True if the user has been assigned any instances to annotate"""
        return len(self.instance_id_ordering) > 0

    def has_annotated(self, instance_id: str) -> bool:
        '''Returns True if the user has annotated the instance with the given ID'''
        return instance_id in self.instance_id_to_label_to_value \
            or instance_id in self.instance_id_to_span_to_value \
            or instance_id in self.instance_id_to_link_to_value \
            or instance_id in self.instance_id_to_event_to_value \
            or instance_id in self._nothing_instance_ids() \
            or (bool(getattr(self, 'instance_id_to_trial', None))
                and instance_id in self._timed_out_instance_ids())

    def clear_all_annotations(self) -> None:
        '''Clears all annotations for this user'''
        self.instance_id_to_label_to_value.clear()
        self.instance_id_to_span_to_value.clear()
        self.instance_id_to_link_to_value.clear()
        self.instance_id_to_event_to_value.clear()
        self.instance_id_to_behavioral_data.clear()
        if isinstance(getattr(self, 'instance_id_to_trial', None), dict):
            self.instance_id_to_trial.clear()
        if isinstance(getattr(self, 'instance_id_to_nothing', None), dict):
            self.instance_id_to_nothing.clear()
        self.ai_hints.clear()

    def clear_instance_annotations(self, instance_id: str) -> None:
        """Clear all annotation state for one instance."""
        self.instance_id_to_label_to_value.pop(instance_id, None)
        self.instance_id_to_span_to_value.pop(instance_id, None)
        self.instance_id_to_link_to_value.pop(instance_id, None)
        self.instance_id_to_event_to_value.pop(instance_id, None)
        self.instance_id_to_behavioral_data.pop(instance_id, None)
        if isinstance(getattr(self, 'instance_id_to_trial', None), dict):
            self.instance_id_to_trial.pop(instance_id, None)
        if isinstance(getattr(self, 'instance_id_to_nothing', None), dict):
            self.instance_id_to_nothing.pop(instance_id, None)
        getattr(self, 'prelabels_resolved_ids', set()).discard(str(instance_id))
        self.ai_hints.pop(instance_id, None)

    def has_remaining_assignments(self) -> bool:
        """Returns True if the user has any remaining instances to annotate."""
        from potato.item_state_management import get_item_state_manager

        has_available_items = get_item_state_manager().has_unlabeled_items_for_user(self)

        if self.max_assignments >= 0:
            # Explicit cap: the user may annotate up to this many items, but should
            # still finish cleanly if the dataset/eligible pool is exhausted first.
            # Injected attention checks and gold items do not count against it --
            # assignment already discounts them, and if this did not, the two
            # disagreed and the annotator was declared finished holding an
            # unreached item.
            from potato.quality_control import count_dataset_items

            annotated = count_dataset_items(self.get_annotated_instance_ids())
            return annotated < self.max_assignments and has_available_items

        return has_available_items

    def find_next_unannotated_index(self) -> Optional[int]:
        """
        Find the index of the next unannotated instance after the current position.

        Searches forward from the current position, wrapping around to the beginning
        if necessary. Returns None if all instances have been annotated.

        Returns:
            Optional[int]: Index of the next unannotated instance, or None if all
                          instances are annotated.
        """
        current_idx = self.get_current_instance_index()
        annotated_ids = self.get_annotated_instance_ids()
        total_instances = len(self.instance_id_ordering)

        if total_instances == 0:
            return None

        # Search forward from current position
        for i in range(current_idx + 1, total_instances):
            instance_id = self.instance_id_ordering[i]
            if instance_id not in annotated_ids:
                return i

        # Wrap around and search from beginning to current position
        for i in range(0, current_idx):
            instance_id = self.instance_id_ordering[i]
            if instance_id not in annotated_ids:
                return i

        # Check current position (in case it's the only unannotated item)
        if current_idx < total_instances:
            instance_id = self.instance_id_ordering[current_idx]
            if instance_id not in annotated_ids:
                return current_idx

        return None  # All instances annotated

    def find_prev_unannotated_index(self) -> Optional[int]:
        """
        Find the index of the previous unannotated instance before the current position.

        Searches backward from the current position, wrapping around to the end
        if necessary. Returns None if all instances have been annotated.

        Returns:
            Optional[int]: Index of the previous unannotated instance, or None if all
                          instances are annotated.
        """
        current_idx = self.get_current_instance_index()
        annotated_ids = self.get_annotated_instance_ids()
        total_instances = len(self.instance_id_ordering)

        if total_instances == 0:
            return None

        # Search backward from current position
        for i in range(current_idx - 1, -1, -1):
            instance_id = self.instance_id_ordering[i]
            if instance_id not in annotated_ids:
                return i

        # Wrap around and search from end to current position
        for i in range(total_instances - 1, current_idx, -1):
            instance_id = self.instance_id_ordering[i]
            if instance_id not in annotated_ids:
                return i

        # Check current position (in case it's the only unannotated item)
        if current_idx < total_instances:
            instance_id = self.instance_id_ordering[current_idx]
            if instance_id not in annotated_ids:
                return current_idx

        return None  # All instances annotated

    # === ICL Verification Tracking Methods ===

    def mark_instance_as_verification(self, instance_id: str, schema_name: str) -> None:
        """
        Mark an instance as an ICL verification task.

        This is called when assigning a verification task to the user. The user
        won't see that it's a verification - it appears as a normal annotation task
        (blind labeling). After they annotate it, we compare their label to the LLM's.

        Args:
            instance_id: The instance ID being verified
            schema_name: The schema being verified
        """
        self.icl_verification_tasks[instance_id] = schema_name

    def is_verification_task(self, instance_id: str) -> bool:
        """
        Check if an instance is a verification task.

        Args:
            instance_id: The instance ID to check

        Returns:
            True if this is a verification task
        """
        return instance_id in self.icl_verification_tasks

    def get_verification_schema(self, instance_id: str) -> Optional[str]:
        """
        Get the schema name for a verification task.

        Args:
            instance_id: The instance ID

        Returns:
            Schema name if this is a verification task, None otherwise
        """
        return self.icl_verification_tasks.get(instance_id)

    def complete_verification_task(self, instance_id: str) -> Optional[str]:
        """
        Complete and remove a verification task, returning the schema.

        This should be called after the user annotates a verification task,
        so we can record the verification result.

        Args:
            instance_id: The instance ID

        Returns:
            Schema name if this was a verification task, None otherwise
        """
        return self.icl_verification_tasks.pop(instance_id, None)

    def get_pending_verification_tasks(self) -> Dict[str, str]:
        """
        Get all pending verification tasks for this user.

        Returns:
            Dictionary mapping instance_id -> schema_name
        """
        return self.icl_verification_tasks.copy()

    def set_max_assignments(self, max_assignments: int) -> None:
        '''Sets the maximum number of items that this user can be assigned'''
        self.max_assignments = max_assignments

    def get_max_assignments(self) -> int:
        '''Returns the maximum number of items that this user can be assigned'''
        return self.max_assignments

    def generate_id_order_mapping(self, id_order):
        """Generate a mapping from instance ID to its position in the ordering."""
        return {id_: i for i, id_ in enumerate(id_order)}

    def prune_missing_assigned_instances(self) -> int:
        """Remove assigned instances that no longer exist in the item manager.

        Called after reloading persisted state so stale injected QC items
        from an older run do not keep resurfacing on every request.
        """
        ism = get_item_state_manager()

        kept_ordering = []
        removed_before_current = 0
        removed_count = 0
        for i, inst_id in enumerate(self.instance_id_ordering):
            if ism.has_item(inst_id):
                kept_ordering.append(inst_id)
            else:
                logger.warning(f"Instance '{inst_id}' in user ordering but not in item manager, removing")
                removed_count += 1
                if i < self.current_instance_index:
                    removed_before_current += 1

        if removed_count == 0:
            return 0

        self.instance_id_ordering = kept_ordering
        self.assigned_instance_ids = set(kept_ordering)
        self.instance_id_to_order = self.generate_id_order_mapping(self.instance_id_ordering)

        if not self.instance_id_ordering:
            self.current_instance_index = -1
        elif self.current_instance_index < 0:
            pass
        else:
            self.current_instance_index = min(
                self.current_instance_index - removed_before_current,
                len(self.instance_id_ordering) - 1,
            )

        logger.info(
            f"Pruned {removed_count} stale assigned instances from user {self.user_id}"
        )
        return removed_count

    def update(self, annotation_order, annotated_instances):
        """
        Updates the entire state of annotations for this user by inserting
        all the data in annotated_instances into this user's state. Typically
        this data is loaded from a file

        NOTE: This is only used to update the entire list of annotations,
        normally when loading all the saved data

        :annotation_order: a list of string instance IDs in the order that this
        user should see those instances.
        :annotated_instances: a list of dictionary objects detailing the
        annotations on each item.
        """

        self.instance_id_to_label_to_value = {}
        for inst in annotated_instances:

            inst_id = inst["id"]
            label_annotations = inst["label_annotations"]
            span_annotations = inst["span_annotations"]

            self.instance_id_to_label_to_value[inst_id] = label_annotations
            self.instance_id_to_span_to_value[inst_id] = span_annotations

            behavior_dict = inst.get("behavioral_data", {})
            self.instance_id_to_behavioral_data[inst_id] = behavior_dict

            # TODO: move this code somewhere else so consent is organized
            # separately
            if re.search("consent", inst_id):
                consent_key = "I want to participate in this research and continue with the study."
                self.consent_agreed = False
                if label_annotations[consent_key].get("Yes") == "true":
                    self.consent_agreed = True

        self.instance_id_ordering = annotation_order
        self.instance_id_to_order = self.generate_id_order_mapping(self.instance_id_ordering)

        # Set the current item to be the one after the last thing that was
        # annotated
        # self.current_instance_index = min(len(self.instance_id_to_labeling),
        #                           len(self.instance_id_ordering)-1)

        annotated_set = set([it['id'] for it in annotated_instances])
        self.current_instance_index = self.instance_id_to_order[annotated_instances[-1]['id']]
        for in_id in self.instance_id_ordering:
            if in_id[-4:] == 'html':
                continue
            if in_id in annotated_set:
                self.current_instance_index = self.instance_id_to_order[in_id]
            else:
                break

    def reorder_remaining_instances(self, new_id_order, preserve_order):

        # Preserve the ordering the user has seen so far for data they've
        # annotated. This also includes items that *other* users have annotated
        # to ensure all items get the same number of annotations (otherwise
        # these items might get re-ordered farther away)
        new_order = [iid for iid in self.instance_id_ordering if iid in preserve_order]

        # Now add all the other IDs
        for iid in new_id_order:
            if iid not in self.instance_id_to_label_to_value:
                new_order.append(iid)

        assert len(new_order) == len(self.instance_id_ordering)

        # Update the user's state
        self.instance_id_ordering = new_order
        self.instance_id_to_order = self.generate_id_order_mapping(self.instance_id_ordering)

    def parse_time_string(self, time_string):
        """
        Parse the time string generated by front end,
        e.g., 'time_string': 'Time spent: 0d 0h 0m 5s '
        """
        time_dict = {}
        items = time_string.strip().split(" ")
        if len(items) != 6:
            return None
        time_dict["day"] = int(items[2][:-1])
        time_dict["hour"] = int(items[3][:-1])
        time_dict["minute"] = int(items[4][:-1])
        time_dict["second"] = int(items[5][:-1])
        time_dict["total_seconds"] = (
            time_dict["second"] + 60 * time_dict["minute"] + 3600 * time_dict["hour"]
        )

        return time_dict

    def total_working_time(self):
        """
        Calculate the amount of time a user have spend on annotation.

        Handles both legacy dict format (with time_string) and new BehavioralData objects.
        """
        from potato.interaction_tracking import BehavioralData

        total_working_seconds = 0
        for inst_id in self.instance_id_to_behavioral_data:
            bd = self.instance_id_to_behavioral_data[inst_id]

            # Handle BehavioralData objects (new format)
            if isinstance(bd, BehavioralData):
                total_working_seconds += bd.total_time_ms / 1000.0
            # Handle dict format (legacy)
            elif isinstance(bd, dict):
                time_string = bd.get("time_string")
                if time_string:
                    parsed = self.parse_time_string(time_string)
                    if parsed:
                        total_working_seconds += parsed["total_seconds"]

        if total_working_seconds < 60:
            total_working_time_str = str(int(total_working_seconds)) + " seconds"
        elif total_working_seconds < 3600:
            total_working_time_str = str(round(total_working_seconds / 60, 1)) + " minutes"
        else:
            total_working_time_str = str(round(total_working_seconds / 3600, 1)) + " hours"

        return (total_working_seconds, total_working_time_str)

    def generate_user_statistics(self):
        statistics = {
            "Annotated instances": self.get_annotation_count(),
            "Total working time": self.total_working_time()[1],
            "Average time on each instance": "N/A",
        }
        if statistics["Annotated instances"] != 0:
            statistics["Average time on each instance"] = "%s seconds" % str(
                round(self.total_working_time()[0] / statistics["Annotated instances"], 1)
            )
        return statistics

    def to_json(self):

        def pp_to_tuple(pp: tuple[UserPhase,str]) -> tuple[str,str]:
            return (str(pp[0]), pp[1])

        def label_to_dict(l: Label) -> dict[str,any]:
            return {
                "schema": l.get_schema(),
                "name": l.get_name()
            }

        def span_to_dict(s: SpanAnnotation) -> dict[str,any]:
            # Use SpanAnnotation.to_dict() as the single source of truth so this
            # stays in sync with to_span() below. Previously this duplicated only
            # schema/name/start/end/title and silently dropped target_field
            # (breaking multi-field span rendering across sessions),
            # id, kb_*, additional_parts and format_coords on every save->reload.
            return s.to_dict()

        def convert_label_dict(d: dict[Label, any]) -> list[tuple[dict[str], str]]:
            return [(label_to_dict(k), v) for k, v in d.items()]

        def convert_span_dict(d: dict[SpanAnnotation, any]) -> list[tuple[dict[str], str]]:
            return [(span_to_dict(k), v) for k, v in d.items()]

        # Do the easy cases first
        d = {
            'user_id': self.user_id,
            'instance_id_ordering': self.instance_id_ordering,
            'current_instance_index': self.current_instance_index,
            'current_phase_and_page': pp_to_tuple(self.current_phase_and_page),
            'completed_phase_and_pages':
                [ pp_to_tuple(pp) for pp in self.completed_phase_and_pages],
            'max_assignments': self.max_assignments,
        }
        # Serialize behavioral data (used for interaction tracking)
        d['instance_id_to_behavioral_data'] = {}
        for instance_id, bd in self.instance_id_to_behavioral_data.items():
            if hasattr(bd, 'to_dict'):
                d['instance_id_to_behavioral_data'][instance_id] = bd.to_dict()
            elif isinstance(bd, dict):
                d['instance_id_to_behavioral_data'][instance_id] = bd
            else:
                d['instance_id_to_behavioral_data'][instance_id] = {}
        d['instance_id_to_label_to_value'] = {k: convert_label_dict(v) for k,v in self.instance_id_to_label_to_value.items()}
        d['instance_id_to_span_to_value'] = {k: convert_span_dict(v) for k,v in self.instance_id_to_span_to_value.items()}
        d['phase_to_page_to_label_to_value'] = {str(k): {k2: convert_label_dict(v2) for k2, v2 in v.items()} for k, v in self.phase_to_page_to_label_to_value.items()}
        d['phase_to_page_to_span_to_value'] = {str(k): {k2: convert_span_dict(v2) for k2, v2 in v.items()} for k, v in self.phase_to_page_to_span_to_value.items()}

        d['training_state'] = self.training_state.to_dict()

        # Pending ICL verification items: without them, an answer given after
        # a restart is not recognised as a verification and never scored.
        d['icl_verification_tasks'] = dict(getattr(self, 'icl_verification_tasks', {}) or {})

        # Category qualification data
        d['qualified_categories'] = list(self.qualified_categories)
        d['category_qualification_scores'] = self.category_qualification_scores

        # Save keyword highlight state for randomization consistency
        d['instance_id_to_keyword_highlight_state'] = self.instance_id_to_keyword_highlight_state

        # Which order each scheme's options were shown in. Persisted so that a
        # study can be corrected for position bias after the fact -- see
        # potato/server_utils/presentation_order.py.
        d['instance_id_to_presentation_order'] = self.instance_id_to_presentation_order

        # Schemes whose answer the annotator locked in, per instance
        # (lock_after_answer; potato/server_utils/answer_lock.py).
        d['instance_id_to_answer_locks'] = getattr(self, 'instance_id_to_answer_locks', {})

        # Which room produced each answer, if any. See
        # instance_id_to_room_provenance in __init__.
        d['instance_id_to_room_provenance'] = getattr(
            self, 'instance_id_to_room_provenance', {})
        # Who in a live collaborative session contributed to a team answer.
        d['instance_id_to_collab_provenance'] = getattr(
            self, 'instance_id_to_collab_provenance', {})
        # A person's review of a machine's answer, from the MCP review form.
        d['instance_id_to_review'] = getattr(self, 'instance_id_to_review', {})
        d['instance_id_to_rationale'] = getattr(self, 'instance_id_to_rationale', {})
        d['instance_id_to_imported'] = getattr(self, 'instance_id_to_imported', {})

        # Save span link annotations
        d['instance_id_to_link_to_value'] = {}
        for instance_id, links in self.instance_id_to_link_to_value.items():
            d['instance_id_to_link_to_value'][instance_id] = {
                link_id: link.to_dict() for link_id, link in links.items()
            }

        # Save event annotations
        d['instance_id_to_event_to_value'] = {}
        for instance_id, events in self.instance_id_to_event_to_value.items():
            d['instance_id_to_event_to_value'][instance_id] = {
                event_id: event.to_dict() for event_id, event in events.items()
            }

        # Save crowdsourcing platform metadata (provider, study/session IDs)
        d['crowd_metadata'] = getattr(self, 'crowd_metadata', {})

        # Experiment-flow record, timed-trial records and prestudy status.
        d['flow_record'] = getattr(self, 'flow_record', {})
        d['instance_id_to_trial'] = getattr(self, 'instance_id_to_trial', {})
        # "Nothing to mark here" answers (schemas/nothing_option.py).
        d['instance_id_to_nothing'] = {
            iid: sorted(names) for iid, names in
            (getattr(self, 'instance_id_to_nothing', {}) or {}).items() if names}
        d['prestudy_passed'] = getattr(self, 'prestudy_passed', None)
        d['prelabels_resolved_ids'] = sorted(getattr(self, 'prelabels_resolved_ids', ()))

        # Whether this participant is a person, and if not, which machine.
        # Absent means human, so a state written before this field existed
        # loads as one. See potato/annotator_origin.py.
        d['origin'] = getattr(self, 'origin', {})

        return d

    def save(self, user_dir: str) -> None:
        '''Saves the user's state to disk using atomic write (temp file + rename).'''
        import tempfile

        # Convert the state to something JSON serializable
        user_state = self.to_json()

        # Ensure directory exists (use exist_ok to avoid race conditions)
        os.makedirs(user_dir, exist_ok=True)

        # Write atomically: write to temp file, then rename
        state_file = os.path.join(user_dir, 'user_state.json')

        # Create temp file in same directory to ensure atomic rename works
        fd, temp_path = tempfile.mkstemp(dir=user_dir, suffix='.tmp')
        try:
            with os.fdopen(fd, 'wt', encoding='utf-8') as outf:
                json.dump(user_state, outf, indent=2)
                outf.flush()
                os.fsync(outf.fileno())  # Ensure data is written to disk
            # Atomic rename (works on POSIX, best-effort on Windows)
            os.replace(temp_path, state_file)
        except Exception:
            # Clean up temp file if something went wrong
            if os.path.exists(temp_path):
                os.unlink(temp_path)
            raise

        self._append_history(user_dir)

    #: Annotation history lives beside user_state.json, appended to rather than
    #: rewritten: user_state.json is written in full on every save, and the
    #: history grows by an entry per save. It was never written at all, so a
    #: restart emptied every annotator's history and with it the suspicious-
    #: activity analysis on the admin dashboard.
    HISTORY_FILE = 'annotation_history.jsonl'

    def _append_history(self, user_dir: str) -> None:
        lock = getattr(self, '_history_lock', None) or threading.Lock()
        with lock:
            history = getattr(self, 'annotation_history', []) or []
            start = getattr(self, '_history_saved', 0)
            pending = history[start:]
            if not pending:
                return
            path = os.path.join(user_dir, self.HISTORY_FILE)
            with open(path, 'at', encoding='utf-8') as out:
                for action in pending:
                    out.write(json.dumps(action.to_dict(), default=str) + '\n')
                out.flush()
                os.fsync(out.fileno())
            self._history_saved = start + len(pending)

    def _load_history(self, user_dir: str) -> None:
        path = os.path.join(user_dir, self.HISTORY_FILE)
        if not os.path.exists(path):
            return
        loaded = []
        with open(path, 'rt', encoding='utf-8') as f:
            for line_no, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    loaded.append(AnnotationAction.from_dict(json.loads(line)))
                except Exception:
                    # A torn last line from a crash mid-append; skip it.
                    logger.warning("Skipping unreadable annotation history line %d in %s",
                                   line_no, path)
        for action in loaded:
            self.annotation_history.append(action)
            self.instance_action_history[action.instance_id].append(action)
        self._history_saved = len(self.annotation_history)

    @staticmethod
    def load(user_dir: str) -> UserState:
        '''Loads the user's state from disk'''
        state_file = os.path.join(user_dir, 'user_state.json')
        if not os.path.exists(state_file):
            raise ValueError(f'User state file not found for user in directory "{user_dir}"')

        with open(state_file, 'rt', encoding='utf-8') as f:
            j = json.load(f)

        user_state = InMemoryUserState.from_json_dict(j)
        user_state._load_history(user_dir)
        user_state._after_history_loaded()
        return user_state

    @classmethod
    def from_json_dict(cls, j: dict, **init_kwargs) -> "InMemoryUserState":
        '''Build a state from the dict to_json() produced, without its history.

        Shared by the file backend and the MySQL backend, which store the same
        document in different places. ``init_kwargs`` go to the constructor of
        ``cls`` after the user id and quota.
        '''
        def to_label(d: dict[str,str]) -> Label:
            return Label(d['schema'], d['name'])

        def to_span(d: dict[str,str]) -> SpanAnnotation:
            return SpanAnnotation(
                d['schema'], d['name'], d['title'], int(d['start']), int(d['end']),
                id=d.get('id'), target_field=d.get('target_field'),
                format_coords=d.get('format_coords'),
                additional_parts=d.get('additional_parts'),
                kb_id=d.get('kb_id'), kb_source=d.get('kb_source'),
                kb_label=d.get('kb_label'),
                attributes=d.get('attributes'),
            )

        def to_phase_and_page(t: tuple[str,str]) -> tuple[UserPhase,str]:
            return (UserPhase.fromstr(t[0]), t[1])

        # Read with .get() and the constructor's own defaults. These were
        # indexed directly, so a state file missing any one of them killed the
        # server at boot with a bare KeyError naming a dict key -- and the
        # writers are not all this class. `potato import --seed-user NAME`
        # writes only `user_id` and `instance_id_to_label_to_value`, so the
        # project it produces printed "Run it:" and then would not start;
        # state files written by older Potatoes are the same shape of problem.
        # An absent key means the user has done nothing yet, which is exactly
        # what a fresh UserState represents.
        user_state = cls(j['user_id'], j.get('max_assignments', -1), **init_kwargs)

        user_state.instance_id_ordering = j.get('instance_id_ordering', [])
        user_state.assigned_instance_ids = set(user_state.instance_id_ordering)
        user_state.instance_id_to_order = user_state.generate_id_order_mapping(
            user_state.instance_id_ordering
        )
        user_state.current_instance_index = j.get('current_instance_index', 0)

        # Restore behavioral data (used for interaction tracking)
        from potato.interaction_tracking import BehavioralData
        behavioral_data = j.get('instance_id_to_behavioral_data', {})
        for instance_id, bd_dict in behavioral_data.items():
            if isinstance(bd_dict, dict):
                user_state.instance_id_to_behavioral_data[instance_id] = BehavioralData.from_dict(bd_dict)
            else:
                user_state.instance_id_to_behavioral_data[instance_id] = bd_dict

        for iid, l2v in j.get('instance_id_to_label_to_value', {}).items():
            user_state.instance_id_to_label_to_value[iid] = {to_label(k): v for k, v in l2v}

        for iid, s2v in j.get('instance_id_to_span_to_value', {}).items():
            user_state.instance_id_to_span_to_value[iid] = {to_span(k): v for k, v in s2v}

        for phase, p2l2lv in j.get('phase_to_page_to_label_to_value', {}).items():
            phase = UserPhase.fromstr(phase)
            for page, lv_list in p2l2lv.items():
                for lv in lv_list:
                    label = lv[0]
                    label = to_label(label)
                    value = lv[1]
                    user_state.phase_to_page_to_label_to_value[phase][page][label] = value

        for phase, p2s2v in j.get('phase_to_page_to_span_to_value', {}).items():
            phase = UserPhase.fromstr(phase)
            for page, sv_list in p2s2v.items():
                for sv in sv_list:
                    span = sv[0]
                    span = to_span(span)
                    value = sv[1]
                    user_state.phase_to_page_to_span_to_value[phase][page][span] = value

        # These require converting the dictionaries back to the original types.
        # Assigned only when present, so the constructor's own starting phase
        # stays authoritative for a state file that never recorded one.
        if 'current_phase_and_page' in j:
            user_state.current_phase_and_page = to_phase_and_page(
                j['current_phase_and_page'])
        if 'completed_phase_and_pages' in j:
            user_state.completed_phase_and_pages = [
                to_phase_and_page(pp) for pp in j['completed_phase_and_pages']
            ]

        # Restore training state if present
        if 'training_state' in j:
            user_state.training_state = TrainingState.from_dict(j['training_state'])

        # Restore category qualification data if present
        if 'qualified_categories' in j:
            user_state.qualified_categories = set(j['qualified_categories'])
        if 'category_qualification_scores' in j:
            user_state.category_qualification_scores = j['category_qualification_scores']

        # Restore keyword highlight state if present
        if 'instance_id_to_keyword_highlight_state' in j:
            user_state.instance_id_to_keyword_highlight_state = j['instance_id_to_keyword_highlight_state']
        if 'instance_id_to_presentation_order' in j:
            user_state.instance_id_to_presentation_order = j['instance_id_to_presentation_order']
        if 'instance_id_to_answer_locks' in j:
            user_state.instance_id_to_answer_locks = {
                str(k): [str(s) for s in v] for k, v in j['instance_id_to_answer_locks'].items()
                if isinstance(v, list)}
        if 'instance_id_to_room_provenance' in j:
            user_state.instance_id_to_room_provenance = j['instance_id_to_room_provenance']
        if 'instance_id_to_collab_provenance' in j:
            user_state.instance_id_to_collab_provenance = j['instance_id_to_collab_provenance']
        if 'instance_id_to_review' in j:
            user_state.instance_id_to_review = j['instance_id_to_review']
        if 'instance_id_to_rationale' in j:
            user_state.instance_id_to_rationale = j['instance_id_to_rationale']
        if 'instance_id_to_imported' in j:
            user_state.instance_id_to_imported = j['instance_id_to_imported']

        # Restore span link annotations if present
        if 'instance_id_to_link_to_value' in j:
            for instance_id, links_dict in j['instance_id_to_link_to_value'].items():
                user_state.instance_id_to_link_to_value[instance_id] = {
                    link_id: SpanLink.from_dict(link_data)
                    for link_id, link_data in links_dict.items()
                }

        # Restore event annotations if present
        if 'instance_id_to_event_to_value' in j:
            for instance_id, events_dict in j['instance_id_to_event_to_value'].items():
                user_state.instance_id_to_event_to_value[instance_id] = {
                    event_id: EventAnnotation.from_dict(event_data)
                    for event_id, event_data in events_dict.items()
                }

        # Restore crowdsourcing platform metadata if present
        user_state.crowd_metadata = j.get('crowd_metadata', {}) or {}

        # Absent in states written before experiment flow existed.
        user_state.flow_record = upgrade_flow_record(j.get('flow_record', {}) or {})
        user_state.instance_id_to_trial = j.get('instance_id_to_trial', {}) or {}
        user_state.instance_id_to_nothing = {
            str(iid): set(names) for iid, names in
            (j.get('instance_id_to_nothing') or {}).items() if names}
        user_state.prestudy_passed = j.get('prestudy_passed')
        user_state.prelabels_resolved_ids = set(j.get('prelabels_resolved_ids') or ())

        # Restore the rater's origin if present. An absent key is a person.
        user_state.origin = j.get('origin', {}) or {}

        try:
            user_state.prune_missing_assigned_instances()
        except Exception:
            pass

        user_state.icl_verification_tasks = dict(j.get('icl_verification_tasks', {}) or {})

        return user_state

    def _after_history_loaded(self) -> None:
        # performance_metrics is derived from the history and was never
        # saved, so it read 0 actions after every restart.
        if self.annotation_history:
            self._update_performance_metrics()


