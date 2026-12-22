"""
Admin Dashboard Module

Admin functionality for the annotation platform,
including dashboard data generation, timing analysis, and configuration management.

The admin dashboard offers:
- Real-time overview of annotation progress and statistics
- Detailed annotator performance metrics and timing analysis
- Instance-level annotation tracking and disagreement analysis
- Configuration management and system state monitoring
- Question and annotation scheme analysis
- User progress tracking and completion statistics
- Comprehensive annotation history tracking and suspicious activity detection
- Performance metrics and quality assurance monitoring
- Session tracking and behavioral analysis

Key Components:
- AdminDashboard: Main class for admin functionality
- AnnotatorTimingData: Data class for annotator timing information
- InstanceData: Data class for instance information and statistics
- Dashboard data generation and analysis functions
- Configuration update and management functions
- AnnotationHistoryAnalyzer: Advanced history analysis and suspicious activity detection

The dashboard provides insights into:
- Overall annotation progress and completion rates
- Individual annotator performance and efficiency
- Annotation quality through disagreement analysis
- System configuration and operational status
- Real-time monitoring of active annotation sessions
- Fine-grained annotation timing and behavioral patterns
- Suspicious activity detection and quality assurance
- Session-based performance analysis

Access Control:
- Admin access is controlled via API key authentication
- Debug mode allows admin access without API key
- All admin endpoints require proper authentication
"""

import json
import logging
import threading
import statistics
import datetime
from typing import Dict, List, Optional, Tuple, Any
from collections import defaultdict, Counter
from dataclasses import dataclass
from flask import request, jsonify, session

from potato.flask_server import (
    config, logger, get_user_state_manager, get_item_state_manager,
    get_users, get_total_annotations
)
from potato.annotation_history import AnnotationHistoryManager, AnnotationAction
from potato.quality_control import get_quality_control_manager
from potato.server_utils.answer_collapse import collapse_entries
from potato.phase import UserPhase


@dataclass
class AnnotatorTimingData:
    """
    Data class for annotator timing information.

    This class encapsulates timing metrics for individual annotators,
    including total annotations, working time, and performance statistics.
    Now enhanced with annotation history tracking and suspicious activity detection.
    """
    user_id: str
    total_annotations: int
    total_seconds: int
    average_seconds_per_annotation: float
    last_activity: Optional[datetime.datetime]
    current_instance_time: Optional[int]
    annotations_per_hour: float
    phase: str
    has_assignments: bool
    remaining_assignments: bool

    # Annotation history metrics
    total_actions: int
    average_action_time_ms: float
    fastest_action_time_ms: int
    slowest_action_time_ms: int
    actions_per_minute: float
    suspicious_score: Optional[float]
    suspicious_level: str
    fast_actions_count: int
    burst_actions_count: int
    session_start_time: Optional[datetime.datetime]
    current_session_duration_minutes: Optional[float]
    recent_actions_count: int  # Actions in last 5 minutes

    # Training metrics
    training_completed: bool
    training_correct_answers: int
    training_total_attempts: int
    training_pass_rate: float
    training_current_question: int
    training_total_questions: int

@dataclass
class InstanceData:
    """
    Data class for instance information.

    This class encapsulates information about annotation instances,
    including annotation counts, disagreement scores, and annotator lists.
    """
    id: str
    text: str
    displayed_text: str
    annotation_count: int
    #: Annotations as a share of the item's cap; None when the item has no
    #: cap (it can always take more, so it is never "complete").
    completion_percentage: Optional[float]
    most_frequent_label: Optional[str]
    label_disagreement: float
    annotators: List[str]
    num_ai_instance: int
    average_time_per_annotation: Optional[float]

def _unwrap_admin_result(result):
    """Normalize an admin method's return to a plain dict.

    Admin methods signal failure by returning ``(payload, status_code)``. When
    one is embedded in another method's response rather than returned straight
    to Flask, the tuple would land in the JSON as a two-element array; unwrap it
    so the caller always sees a dict.
    """
    if isinstance(result, tuple):
        return result[0]
    return result


def _memo_issue_counts(config) -> Dict[str, Any]:
    """Open and resolved issue counts, or nothing when memos are off."""
    try:
        from potato.memos.api import memos_enabled
        if not memos_enabled(config):
            return {}
        from potato.memos import store
        issues = store.list_issues(config.get("task_dir", "."),
                                   config.get("annotation_task_name") or "default")
    except Exception as exc:  # noqa: BLE001 - the overview must still load
        logging.getLogger(__name__).warning("Could not count memo issues: %s", exc)
        return {}
    return {"open_issues": sum(1 for m in issues if m.get("status") == "open"),
            "resolved_issues": sum(1 for m in issues if m.get("status") == "resolved")}



def _code_filter():
    """``known(schema, name)``: whether ``name`` is one of the scheme's
    configured labels (for a codebook scheme, the live codebook's codes).

    The save path stores whatever label names a page posts, so a code no
    scheme declares is not a code: counting it let one annotator's invented
    names make the co-occurrence and agreement views quadratic in them. A
    scheme with no label list is not filtered."""
    allowed: Dict[str, set] = {}
    for scheme in (config.get("annotation_schemes") or []):
        if not isinstance(scheme, dict) or not scheme.get("labels"):
            continue
        names = set()
        for label in scheme.get("labels") or []:
            name = label.get("name") if isinstance(label, dict) else label
            if name is not None:
                names.add(str(name))
        allowed[scheme.get("name")] = names

    def known(schema, name) -> bool:
        names = allowed.get(schema)
        return names is None or str(name) in names
    return known


def _overlapping_code_pairs(marks) -> set:
    """Pairs of different codes whose spans overlap on the same field.
    ``marks`` is ``[(code, field, start, end)]``; overlap is half-open.

    Each code's spans are merged first, so a sweep holds at most one open
    interval per code: the cost follows spans times codes, not spans
    squared."""
    from potato.codebook.agreement import _merge
    by_field: Dict[str, Dict[str, list]] = {}
    for code, field, start, end in marks:
        by_field.setdefault(field, {}).setdefault(code, []).append((start, end))
    pairs: set = set()
    for by_code in by_field.values():
        events = sorted((start, end, code) for code, spans in by_code.items()
                        for start, end in _merge(spans))
        active: list = []
        for start, end, code in events:
            active = [(e, c) for e, c in active if e > start]
            for _, other in active:
                if other != code:
                    pairs.add(tuple(sorted((code, other))))
            active.append((end, code))
    return pairs

class AdminDashboard:
    """
    Main class for admin dashboard functionality.

    This class provides comprehensive admin features including dashboard
    data generation, timing analysis, configuration management, and
    system monitoring capabilities.
    """

    def __init__(self):
        """Initialize the admin dashboard."""
        self.logger = logging.getLogger(__name__)

    def check_admin_access(self) -> bool:
        """
        Check if the current request has admin access via API key.

        Validates against all key sources (config, env var, auto-generated file)
        and accepts keys from X-API-Key header or session.

        Returns:
            bool: True if admin access is granted, False otherwise
        """
        from potato.server_utils.rbac import get_rbac_manager, Permission
        return get_rbac_manager().check(
            Permission.VIEW_ADMIN_DASHBOARD, request, session
        )

    def get_dashboard_overview(self) -> Dict[str, Any]:
        """
        Get comprehensive dashboard overview data.

        This method generates a complete overview of the annotation system,
        including user statistics, annotation progress, and system configuration.

        Returns:
            Dict containing overview statistics with the following structure:
            - overview: User counts, annotation counts, completion percentages
            - config: System configuration and settings

        Side Effects:
            - Logs errors if data generation fails
        """
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403

        try:
            from potato.server_utils.progress_stats import compute_project_progress

            usm = get_user_state_manager()

            # Get all users and their states
            users = get_users()

            # Project-level aggregate progress (shared with the annotator-facing
            # progress dashboard so the two never drift).
            progress = compute_project_progress()
            total_annotations = progress["total_annotations"]
            total_items = progress["total_items"]
            items_with_annotations = progress["items_with_annotations"]
            completion_percentage = progress["completion_percentage"]
            total_assignments = progress["total_assignments"]
            active_users = progress["active_annotators"]

            # Admin-only extras: completed-user count and total working time.
            completed_users = 0
            total_working_time = 0
            for username in users:
                user_state = usm.get_user_state(username)
                if user_state:
                    if user_state.get_phase().name.lower() == "done":
                        completed_users += 1

                    # Get timing data
                    timing_data = self._get_annotator_timing_data(username)
                    if timing_data:
                        total_working_time += timing_data.total_seconds

            # Format total working time. The seconds are a float sum, and
            # floor-dividing a float keeps it a float, so this printed
            # "0.0h 7.0m". Whole minutes, and no "0h" in front of them.
            total_seconds_int = int(round(total_working_time))
            hours, minutes = total_seconds_int // 3600, (total_seconds_int % 3600) // 60
            formatted_time = f"{hours}h {minutes}m" if hours else f"{minutes}m"

            # Items carrying more annotations than the cap asked for. The
            # assignment relaxation can hand out an item that is held but
            # unanswered, so two annotators can both be assigned an item
            # neither has submitted; nothing re-checks the cap at
            # submission. Left uncounted, an agreement number computed
            # over those items is quietly not the design configured.
            try:
                over_collected = (
                    get_item_state_manager().count_over_collected_items())
            except Exception:
                self.logger.debug("over-collection count unavailable",
                                  exc_info=True)
                over_collected = {}

            return {
                "overview": {
                    "over_collected_items": len(over_collected),
                    "over_collected_item_ids": sorted(over_collected)[:20],
                    "total_users": len(users),
                    "active_users": active_users,
                    "completed_users": completed_users,
                    "total_annotations": total_annotations,
                    "total_items": total_items,
                    "items_with_annotations": items_with_annotations,
                    "completion_percentage": completion_percentage,
                    "total_assignments": total_assignments,
                    "total_working_time": formatted_time,
                    "total_working_seconds": total_seconds_int,
                    "average_annotations_per_item": round(total_annotations / total_items, 1) if total_items > 0 else 0,
                    **_memo_issue_counts(config),
                },
                # The limits assignment uses now (-1 for none), as
                # effective_config() reports them. The config keys read here
                # before showed "No limit" for a cap set with
                # num_annotators_per_item or per_annotator_quota.default.
                "config": {
                    "annotation_task_name": config.get("annotation_task_name", "Unknown"),
                    "max_annotations_per_user": self._effective_user_limit()[0],
                    "max_annotations_per_item": get_item_state_manager().max_annotations_per_item,
                    "assignment_strategy": config.get("assignment_strategy", "fixed_order"),
                    "debug_mode": config.get("debug", False)
                }
            }

        except Exception as e:
            self.logger.exception("Error getting dashboard overview")
            return {"error": "Failed to get dashboard overview; see the server log"}, 500

    def get_annotators_data(self) -> Dict[str, Any]:
        """
        Get detailed annotator data including timing information.

        Returns:
            Dict containing annotator data with timing analysis
        """
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403

        try:
            usm = get_user_state_manager()
            users = get_users()
            annotators_data = []
            qc = get_quality_control_manager()


            for username in users:
                user_state = usm.get_user_state(username)
                if user_state:
                    timing_data = self._get_annotator_timing_data(username)
                    if timing_data:
                        from potato.annotator_origin import origin_of
                        origin = origin_of(user_state)
                        annotators_data.append({
                            "user_id": timing_data.user_id,
                            # human, llm or tool. Without it a machine's row
                            # read as a person working at machine speed.
                            "origin_kind": origin.get("kind", "human"),
                            # So the row can say so and offer to lift it.
                            "qc_blocked": bool(qc and qc.is_user_blocked(username)),
                            "qc_block_reason": (
                                ("gold_accuracy" if qc.is_gold_blocked(username)
                                 else "attention_checks")
                                if qc and qc.is_user_blocked(username) else None),
                            "total_annotations": timing_data.total_annotations,
                            "completion_percentage": self._calculate_completion_percentage(timing_data.user_id),
                            "total_seconds": timing_data.total_seconds,
                            "average_seconds_per_annotation": timing_data.average_seconds_per_annotation,
                            "annotations_per_hour": timing_data.annotations_per_hour,
                            "phase": timing_data.phase,
                            "has_assignments": timing_data.has_assignments,
                            "remaining_assignments": timing_data.remaining_assignments,
                            "max_assignments": user_state.get_max_assignments(),
                            "last_activity": timing_data.last_activity.isoformat() if timing_data.last_activity else None,
                            "current_instance_time": timing_data.current_instance_time,

                            # NEW: Annotation history metrics
                            "total_actions": timing_data.total_actions,
                            "average_action_time_ms": timing_data.average_action_time_ms,
                            "fastest_action_time_ms": timing_data.fastest_action_time_ms if timing_data.fastest_action_time_ms != float('inf') else None,
                            "slowest_action_time_ms": timing_data.slowest_action_time_ms,
                            "actions_per_minute": timing_data.actions_per_minute,
                            "suspicious_score": timing_data.suspicious_score,
                            "suspicious_level": timing_data.suspicious_level,
                            "fast_actions_count": timing_data.fast_actions_count,
                            "burst_actions_count": timing_data.burst_actions_count,
                            "session_start_time": timing_data.session_start_time.isoformat() if timing_data.session_start_time else None,
                            "current_session_duration_minutes": timing_data.current_session_duration_minutes,
                            "recent_actions_count": timing_data.recent_actions_count,

                            # Training metrics
                            "training_completed": timing_data.training_completed,
                            "training_correct_answers": timing_data.training_correct_answers,
                            "training_total_attempts": timing_data.training_total_attempts,
                            "training_pass_rate": round(timing_data.training_pass_rate, 2),
                            "training_current_question": timing_data.training_current_question,
                            "training_total_questions": timing_data.training_total_questions
                        })

            # Sort by suspicious score (highest first); unscored last.
            annotators_data.sort(
                key=lambda x: (x["suspicious_score"] is not None,
                               x["suspicious_score"] or 0),
                reverse=True)
            scored = [a["suspicious_score"] for a in annotators_data
                      if a["suspicious_score"] is not None]

            return {
                "total_annotators": len(annotators_data),
                "annotators": annotators_data,
                "summary": {
                    "high_suspicious_count": len([a for a in annotators_data if a["suspicious_level"] in ["High", "Very High"]]),
                    "medium_suspicious_count": len([a for a in annotators_data if a["suspicious_level"] == "Medium"]),
                    "low_suspicious_count": len([a for a in annotators_data if a["suspicious_level"] == "Low"]),
                    "normal_count": len([a for a in annotators_data if a["suspicious_level"] == "Normal"]),
                    "not_enough_data_count": len([a for a in annotators_data if a["suspicious_score"] is None]),
                    "average_suspicious_score": sum(scored) / len(scored) if scored else None
                }
            }

        except Exception as e:
            self.logger.exception("Error getting annotators data")
            return {"error": "Failed to get annotators data; see the server log"}, 500

    def get_annotation_history_data(self, user_id: Optional[str] = None,
                                   instance_id: Optional[str] = None,
                                   minutes: Optional[int] = None) -> Dict[str, Any]:
        """
        Get detailed annotation history data with filtering options.

        Args:
            user_id: Optional user ID to filter by
            instance_id: Optional instance ID to filter by
            minutes: Optional time window in minutes

        Returns:
            Dict containing annotation history data
        """
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403

        try:
            usm = get_user_state_manager()

            if user_id:
                # Get history for specific user
                user_state = usm.get_user_state(user_id)
                if not user_state:
                    return {"error": f"User {user_id} not found"}, 404

                actions = user_state.get_annotation_history(instance_id)
                if minutes:
                    actions = user_state.get_recent_actions(minutes)

                return self._format_annotation_history(actions, user_id)
            else:
                # Get history for all users
                all_actions = []
                users = get_users()

                for username in users:
                    user_state = usm.get_user_state(username)
                    if user_state:
                        user_actions = user_state.get_annotation_history(instance_id)
                        if minutes:
                            user_actions = user_state.get_recent_actions(minutes)
                        all_actions.extend(user_actions)

                return self._format_annotation_history(all_actions, "all_users")

        except Exception as e:
            self.logger.exception("Error getting annotation history data")
            return {"error": "Failed to get annotation history data; see the server log"}, 500

    def get_suspicious_activity_data(self) -> Dict[str, Any]:
        """
        Get comprehensive suspicious activity analysis.

        Returns:
            Dict containing suspicious activity data
        """
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403

        try:
            usm = get_user_state_manager()
            users = get_users()
            suspicious_data = []

            for username in users:
                user_state = usm.get_user_state(username)
                if user_state:
                    suspicious_actions = user_state.get_suspicious_activity()
                    if suspicious_actions:
                        suspicious_data.append({
                            "user_id": username,
                            "suspicious_actions_count": len(suspicious_actions),
                            "suspicious_actions": [
                                {
                                    "action_id": action.action_id,
                                    "timestamp": action.timestamp.isoformat(),
                                    "instance_id": action.instance_id,
                                    "action_type": action.action_type,
                                    "schema_name": action.schema_name,
                                    "label_name": action.label_name,
                                    "server_processing_time_ms": action.server_processing_time_ms,
                                    "session_id": action.session_id
                                }
                                for action in suspicious_actions[:10]  # Limit to 10 most recent
                            ]
                        })

            return {
                "total_users_with_suspicious_activity": len(suspicious_data),
                "suspicious_activity": suspicious_data
            }

        except Exception as e:
            self.logger.exception("Error getting suspicious activity data")
            return {"error": "Failed to get suspicious activity data; see the server log"}, 500

    def get_instances_data(self, page: int = 1, page_size: int = 25,
                          sort_by: str = "annotation_count", sort_order: str = "desc",
                          filter_completion: Optional[str] = None,
                          filter_annotator: Optional[str] = None,
                          filter_label: Optional[str] = None,
                          min_disagreement: Optional[float] = None) -> Dict[str, Any]:
        """
        Get paginated instances data with sorting and filtering.

        Args:
            page: Page number (1-based)
            page_size: Number of instances per page
            sort_by: Field to sort by (annotation_count, completion_percentage, disagreement, id)
            sort_order: Sort order (asc, desc)
            filter_completion: Filter by completion status (completed, incomplete, all)
            filter_annotator: Only items this annotator has annotated
            filter_label: Only items where someone chose this label, written
                ``scheme::label`` or as a bare label name (any scheme)
            min_disagreement: Only items whose label disagreement (share of
                votes not for the modal label, 0 to 1) is at least this

        Returns:
            Dict containing paginated instances data
        """
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403

        try:
            ism = get_item_state_manager()
            items = ism.items()

            # One pass over annotators for every statistic below. Asking the
            # single-instance helpers for each item instead would re-walk every
            # annotator per item, and the label helper would rebuild each
            # annotator's whole annotation set on every one of those walks.
            aggregates = self._build_instance_aggregates()

            # Convert items to InstanceData objects
            instances_data = []
            label_summaries: Dict[str, List[Dict[str, Any]]] = {}
            labels_by_item: Dict[str, Dict[str, List[str]]] = {}
            for item in items:
                item_id = item.get_id()
                annotators = ism.get_annotators_for_item(item_id)
                annotation_count = len(annotators) if annotators else 0

                # Against the cap assignment uses for this item: the running
                # default (num_annotators_per_item, the deprecated
                # max_annotations_per_item, or a live edit) or the item's own
                # required_annotations. Reading config["max_annotations_per_
                # item"] missed num_annotators_per_item, and every annotated
                # item then showed 100% and counted as completed.
                cap = ism._get_annotator_cap_for_item(item_id)
                if cap > 0:
                    completion_percentage = min(100, (annotation_count / cap) * 100)
                elif cap == 0:
                    completion_percentage = 100
                else:
                    # No cap: the item is never finished collecting, so no
                    # percentage (it used to read 100% after one annotation).
                    completion_percentage = None

                stats = aggregates.get(item_id)
                if stats is None:
                    most_frequent_label, disagreement = None, 0.0
                    avg_time = None
                    ai_count = 0
                else:
                    most_frequent_label, disagreement = self._label_stats_from_names(stats["labels"])
                    label_summaries[item_id] = self._label_summary_by_schema(
                        stats.get("labels_by_schema") or {})
                    labels_by_item[item_id] = stats.get("labels_by_schema") or {}
                    timed = stats["timed_count"]
                    avg_time = stats["total_seconds"] / timed if timed else None
                    ai_count = stats["ai_count"]

                instance_data = InstanceData(
                    id=item_id,
                    text=item.get_text(),
                    displayed_text=item.get_displayed_text(),
                    annotation_count=annotation_count,
                    completion_percentage=completion_percentage,
                    most_frequent_label=most_frequent_label,
                    label_disagreement=disagreement,
                    annotators=list(annotators) if annotators else [],
                    average_time_per_annotation=avg_time,
                    num_ai_instance=ai_count
                )
                instances_data.append(instance_data)

            # Every annotator and chosen label, before filtering: the page
            # offers these as the filters' choices.
            filter_options = {
                "annotators": sorted({a for i in instances_data for a in (i.annotators or [])}),
                "labels": sorted({f"{schema}::{name}"
                                  for by_schema in labels_by_item.values()
                                  for schema, names in (by_schema or {}).items()
                                  for name in (names or [])}),
            }

            # Apply filters. An item with no cap is never complete.
            if filter_completion == "completed":
                instances_data = [i for i in instances_data if self._is_complete(i)]
            elif filter_completion == "incomplete":
                instances_data = [i for i in instances_data if not self._is_complete(i)]
            if filter_annotator:
                instances_data = [i for i in instances_data
                                  if filter_annotator in (i.annotators or [])]
            if filter_label:
                schema, _, name = filter_label.partition("::")

                def _has_label(item_id):
                    by_schema = labels_by_item.get(item_id) or {}
                    # `schema::label` (a label may itself contain "::"), or
                    # a bare label in any schema.
                    if name and name in (by_schema.get(schema) or []):
                        return True
                    return any(filter_label in names for names in by_schema.values())
                instances_data = [i for i in instances_data if _has_label(i.id)]
            if min_disagreement is not None:
                instances_data = [i for i in instances_data
                                  if i.label_disagreement >= min_disagreement]

            # Apply sorting
            reverse = sort_order.lower() == "desc"
            if sort_by == "annotation_count":
                instances_data.sort(key=lambda x: x.annotation_count, reverse=reverse)
            elif sort_by == "completion_percentage":
                # Uncapped items (no percentage) sort below 0%.
                instances_data.sort(
                    key=lambda x: -1 if x.completion_percentage is None else x.completion_percentage,
                    reverse=reverse)
            elif sort_by == "disagreement":
                instances_data.sort(key=lambda x: x.label_disagreement, reverse=reverse)
            elif sort_by == "id":
                instances_data.sort(key=lambda x: x.id, reverse=reverse)
            elif sort_by == "average_time":
                instances_data.sort(key=lambda x: x.average_time_per_annotation or 0, reverse=reverse)

            # Apply pagination
            total_instances = len(instances_data)
            start_idx = (page - 1) * page_size
            end_idx = start_idx + page_size
            paginated_instances = instances_data[start_idx:end_idx]

            # Convert to serializable format
            serialized_instances = []
            for instance in paginated_instances:
                serialized_instances.append({
                    "id": instance.id,
                    "text": instance.text[:100] + "..." if len(instance.text) > 100 else instance.text,
                    "displayed_text": instance.displayed_text[:100] + "..." if len(instance.displayed_text) > 100 else instance.displayed_text,
                    "annotation_count": instance.annotation_count,
                    "completion_percentage": (None if instance.completion_percentage is None
                                              else round(instance.completion_percentage, 1)),
                    "most_frequent_label": instance.most_frequent_label,
                    "label_summary_by_schema": label_summaries.get(instance.id, []),
                    "label_disagreement": round(instance.label_disagreement, 2),
                    "annotators": instance.annotators,
                    "num_ai_instance": instance.num_ai_instance,
                    "average_time_per_annotation": self._format_seconds(instance.average_time_per_annotation) if instance.average_time_per_annotation else None
                })

            return {
                "instances": serialized_instances,
                "filter_options": filter_options,
                "pagination": {
                    "page": page,
                    "page_size": page_size,
                    "total_instances": total_instances,
                    "total_pages": (total_instances + page_size - 1) // page_size,
                    "has_next": end_idx < total_instances,
                    "has_prev": page > 1
                },
                "summary": {
                    "completed_instances": len([i for i in instances_data if self._is_complete(i)]),
                    "incomplete_instances": len([i for i in instances_data if not self._is_complete(i)]),
                    "uncapped_instances": len([i for i in instances_data
                                               if i.completion_percentage is None]),
                    "average_annotations_per_instance": round(sum(i.annotation_count for i in instances_data) / len(instances_data), 1) if instances_data else 0,
                    "average_disagreement": round(sum(i.label_disagreement for i in instances_data) / len(instances_data), 2) if instances_data else 0
                }
            }

        except Exception as e:
            self.logger.exception("Error getting instances data")
            return {"error": "Failed to get instances data; see the server log"}, 500

    @staticmethod
    def _is_complete(instance: "InstanceData") -> bool:
        """Whether the item has every annotation its cap asks for. An item
        with no cap (completion_percentage None) never does."""
        return (instance.completion_percentage is not None
                and instance.completion_percentage >= 100)

    #: Strategies the running server can switch to: they need nothing built
    #: at startup. Any other strategy works only as the configured one (an
    #: active-learning model, LLM prelabels, embedding clusters, cohorts or
    #: a triage scorer are set up when the server starts).
    LIVE_STRATEGIES = ("random", "fixed_order", "least_annotated", "max_diversity")

    EDITABLE_CONFIG = ("max_annotations_per_user", "max_annotations_per_item",
                       "assignment_strategy")

    #: One config change at a time: each is checked and then applied.
    _config_lock = threading.Lock()

    def startup_strategy(self) -> str:
        strat = config.get("assignment_strategy")
        if isinstance(strat, dict):
            strat = strat.get("name")
        if isinstance(strat, str) and strat:
            return strat
        return get_item_state_manager().assignment_strategy.value

    def switchable_strategies(self) -> List[str]:
        out = list(self.LIVE_STRATEGIES)
        if getattr(self, "_startup_strategy", None) is None:
            self._startup_strategy = self.startup_strategy()
        start = self._startup_strategy
        if start not in out:
            out.append(start)
        return out

    @staticmethod
    def _effective_user_limit() -> Tuple[Any, bool]:
        """The study-wide per-annotator limit new annotators get, and whether
        ``max_annotations_per_user`` is what sets it.

        ``per_annotator_quota.default`` comes first in
        ``UserStateManager._resolve_user_quota``, so when it is set
        ``max_annotations_per_user`` is never read: editing it changed the
        number the dashboard showed and nobody's limit.

        Any default that is present locks the field, the same test
        ``_resolve_user_quota`` makes (``is not None``). A value that is not
        an integer is reported as given; ``_resolve_user_quota`` raises on
        it, and treating it as absent here made the field editable while
        the edit still reached nobody.
        """
        usm = get_user_state_manager()
        quota = getattr(usm, "per_annotator_quota", None) or {}
        default = quota.get("default") if isinstance(quota, dict) else None
        if default is not None:
            try:
                return int(default), False
            except (TypeError, ValueError):
                return default, False
        return usm.get_max_annotations_per_user(), True

    def effective_config(self) -> Dict[str, Any]:
        """The settings assignment is using now (the running managers' values,
        which is what an edit changes), not the startup config."""
        ism = get_item_state_manager()
        user_limit, user_limit_editable = self._effective_user_limit()
        return {
            "max_annotations_per_user": user_limit,
            # False under per_annotator_quota.default: the page disables the
            # field, and an edit is refused with 409.
            "max_annotations_per_user_editable": user_limit_editable,
            "max_annotations_per_item": ism.max_annotations_per_item,
            "assignment_strategy": ism.assignment_strategy.value,
            "switchable_strategies": self.switchable_strategies(),
        }

    def update_config(self, config_updates: Dict[str, Any]) -> Dict[str, Any]:
        """
        Change assignment settings on the running server.

        The item and user managers read these settings once at startup, so
        writing only the config dict changed what the dashboard showed and
        nothing else. Each change is applied to the manager that uses it.
        Every key is checked before any is applied, and an unknown key is
        refused rather than ignored.

        Args:
            config_updates: Any of ``max_annotations_per_user``,
                ``max_annotations_per_item`` (an integer, -1 for no limit) and
                ``assignment_strategy``.

        Returns:
            Dict containing update result, or (error dict, status)
        """
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403
        if not isinstance(config_updates, dict):
            return {"error": "Send a JSON object"}, 400

        unknown = sorted(str(k) for k in config_updates if k not in self.EDITABLE_CONFIG)
        if unknown:
            return {"error": f"These settings cannot be changed here: {', '.join(unknown)}. "
                             f"Editable: {', '.join(self.EDITABLE_CONFIG)}"}, 400

        for key in ("max_annotations_per_user", "max_annotations_per_item"):
            if key in config_updates:
                value = config_updates[key]
                if isinstance(value, bool) or not isinstance(value, int) or value < -1:
                    return {"error": f"Invalid value for {key}: must be an integer >= -1"}, 400

        if "max_annotations_per_user" in config_updates \
                and not self._effective_user_limit()[1]:
            return {"error": (
                "per_annotator_quota.default sets every annotator's limit, so "
                "max_annotations_per_user is not read and changing it would change "
                "nobody's limit. Change an annotator's limit on the Annotators tab, "
                "or remove per_annotator_quota.default from the config and restart.")}, 409

        if "assignment_strategy" in config_updates:
            value = config_updates["assignment_strategy"]
            if value not in self.switchable_strategies():
                return {"error": (
                    f"Assignment strategy {value!r} cannot be switched to on a running "
                    f"server. Switchable now: {', '.join(self.switchable_strategies())}. "
                    "Set assignment_strategy in the config and restart for any other.")}, 409

        # 0 means no limit, as it does in the config (resolve_num_annotators_per_item).
        updates = {k: (-1 if k != "assignment_strategy" and v == 0 else v)
                   for k, v in config_updates.items()}
        nap = config.get("num_annotators_per_item")

        with self._config_lock:
            try:
                return self._apply_config(updates, nap)
            except Exception:
                self.logger.exception("Error updating config")
                return {"error": "Failed to update config; see the server log"}, 500

    def _apply_config(self, config_updates: Dict[str, Any], nap: Any) -> Dict[str, Any]:
        """Apply checked updates to the managers (under ``_config_lock``)."""
        from potato.item_state_management import AssignmentStrategy
        ism = get_item_state_manager()
        usm = get_user_state_manager()
        self.switchable_strategies()  # pins the startup strategy first
        updated_fields = []

        if "max_annotations_per_item" in config_updates:
            value = config_updates["max_annotations_per_item"]
            # Written where the cap is read from (resolve_num_annotators_
            # per_item's order), so the config agrees with the server.
            if isinstance(nap, int) and not isinstance(nap, bool):
                config["num_annotators_per_item"] = value
            elif isinstance(nap, dict):
                nap["default"] = value
            elif "max_annotations_per_item" in config or \
                    "min_annotators_per_instance" not in config:
                config["max_annotations_per_item"] = value
            else:
                config["min_annotators_per_instance"] = value
            # Also puts back items retired at the old cap that are now
            # below the new one; setting the attribute alone left them
            # out of the queue every strategy walks.
            ism.set_default_annotator_cap(value)
            updated_fields.append("max_annotations_per_item")

        if "max_annotations_per_user" in config_updates:
            value = config_updates["max_annotations_per_user"]
            previous = usm.get_max_annotations_per_user()
            config["max_annotations_per_user"] = value
            usm.set_max_annotations_per_user(value)
            # Each annotator's limit was copied when they joined. Move
            # those still on the old study-wide limit; a limit set for
            # one person (by name, role or the admin) stays.
            for state in usm.get_all_users():
                uid = state.get_user_id()
                if usm._resolve_user_quota(uid) == value and \
                        state.get_max_assignments() == previous:
                    state.set_max_assignments(value)
            updated_fields.append("max_annotations_per_user")

        if "assignment_strategy" in config_updates:
            value = config_updates["assignment_strategy"]
            if not isinstance(config.get("assignment_strategy"), dict):
                config["assignment_strategy"] = value
            else:
                config["assignment_strategy"]["name"] = value
            ism.assignment_strategy = AssignmentStrategy.fromstr(value)
            updated_fields.append("assignment_strategy")

        return {
            "status": "success",
            "message": f"Updated configuration fields: {', '.join(updated_fields)}",
            "updated_fields": updated_fields,
            "config": self.effective_config(),
        }

    def get_questions_data(self) -> Dict[str, Any]:
        """
        Get aggregate analysis data for each annotation schema/question.

        Returns:
            Dict containing questions data with visualizations for different annotation types
        """
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403

        try:
            ism = get_item_state_manager()
            annotation_schemes = config.get("annotation_schemes", [])
            questions_data = []

            users = get_users()

            for scheme in annotation_schemes:
                scheme_name = scheme.get("name", "Unknown")
                annotation_type = scheme.get("annotation_type", "unknown")

                all_annotations = []
                item_annotations = {}

                for item in ism.items():
                    item_id = item.get_id()
                    item_annotations[item_id] = []

                    for username in users:
                        user_state = get_user_state_manager().get_user_state(username)
                        if not user_state:
                            continue
                        # One answer per annotator, through the same collapse
                        # the export and display logic use. Each stored Label
                        # used to be appended separately as its NAME, so a
                        # slider read as the string "slider" (no numbers to
                        # chart), a text box as "text", and a multiselect as
                        # one string per tick, which the list-only multiselect
                        # analysis never counted.
                        entries = []
                        for label, value in user_state.get_label_annotations(item_id).items():
                            if hasattr(label, 'get_schema'):
                                label_schema, label_name = label.get_schema(), label.get_name()
                            elif hasattr(label, 'schema'):
                                label_schema = label.schema
                                label_name = getattr(label, 'name', None)
                            elif isinstance(label, str):
                                label_schema, label_name = label, None
                            else:
                                continue
                            if label_schema == scheme_name:
                                entries.append((label_name, value))
                        if not entries:
                            continue
                        answer, _w, _m = collapse_entries(
                            entries, schema=scheme_name, annotation_type=annotation_type)
                        if answer is None and annotation_type in ["radio", "select"]:
                            # A schema-keyed record holding the answer as a
                            # dict ({"name": "positive", "score": 0.97}).
                            answer = next((v for _n, v in entries if isinstance(v, dict)), None)
                        if answer is None:
                            continue

                        if annotation_type in ["radio", "select"]:
                            answer = self._normalize_categorical_value(answer)
                        elif annotation_type == "multiselect":
                            answer = [
                                normalized for normalized in (
                                    self._normalize_categorical_value(v)
                                    for v in (answer if isinstance(answer, list) else [answer]))
                                if normalized is not None
                            ]

                        if answer is not None and answer != []:
                            all_annotations.append(answer)
                            item_annotations[item_id].append(answer)

                analysis = self._analyze_annotation_scheme(
                    annotation_type, scheme, all_annotations, item_annotations
                )

                questions_data.append({
                    "name": scheme_name,
                    "type": annotation_type,
                    "description": scheme.get("description", ""),
                    "total_annotations": len(all_annotations),
                    "items_with_annotations": len([item_id for item_id, annotations in item_annotations.items() if annotations]),
                    "analysis": analysis
                })

            return {
                "questions": questions_data,
                "summary": {
                    "total_questions": len(questions_data),
                    "total_annotations": sum(q["total_annotations"] for q in questions_data),
                    "question_types": list(set(q["type"] for q in questions_data))
                }
            }

        except Exception as e:
            self.logger.exception("Error getting questions data")
            return {"error": "Failed to get questions data; see the server log"}, 500

    def _analyze_annotation_scheme(self, annotation_type: str, scheme: dict,
                                 all_annotations: list, item_annotations: dict) -> dict:
        """
        Analyze annotations based on their type and generate appropriate visualizations.
        """
        if not all_annotations:
            return {"error": "No annotations found"}

        analysis = {
            "type": annotation_type,
            "total_count": len(all_annotations)
        }

        if annotation_type in ["radio", "select"]:
            normalized_annotations = [
                normalized for normalized in
                (self._normalize_categorical_value(annotation) for annotation in all_annotations)
                if normalized is not None
            ]
            if not normalized_annotations:
                return {"error": "No annotations found"}

            label_counts = Counter(normalized_annotations)
            raw_labels = scheme.get("labels", [])
            labels = [
                normalized for normalized in
                (self._normalize_categorical_value(label) for label in raw_labels)
                if normalized is not None
            ]

            analysis.update({
                "visualization_type": "histogram",
                "data": {
                    "labels": labels,
                    "counts": [label_counts.get(label, 0) for label in labels],
                    "percentages": [round(label_counts.get(label, 0) / len(normalized_annotations) * 100, 1)
                                  for label in labels]
                },
                "most_common": label_counts.most_common(1)[0] if label_counts else None,
                "agreement_score": self._calculate_agreement_score(item_annotations)
            })
        elif annotation_type == "multiselect":
            # Multi-label data - show label frequency and co-occurrence
            label_counts = Counter()
            co_occurrence = defaultdict(int)
            labels = [
                normalized for normalized in
                (self._normalize_categorical_value(label) for label in scheme.get("labels", []))
                if normalized is not None
            ]

            for annotations in item_annotations.values():
                for annotation in annotations:
                    if not isinstance(annotation, list):
                        continue
                    chosen = sorted(set(annotation))
                    label_counts.update(chosen)
                    # Co-occurrence is two labels chosen together by ONE
                    # annotator. Pairing labels across different annotators
                    # measured disagreement, not co-occurrence.
                    for i, label1 in enumerate(chosen):
                        for label2 in chosen[i + 1:]:
                            co_occurrence[f"{label1}|{label2}"] += 1

            analysis.update({
                "visualization_type": "multiselect_analysis",
                "data": {
                    "labels": labels,
                    "counts": [label_counts.get(label, 0) for label in labels],
                    # Share of answers that chose the label.
                    "percentages": [round(label_counts.get(label, 0) / len(all_annotations) * 100, 1)
                                  for label in labels],
                    "co_occurrence": dict(co_occurrence)
                },
                "most_common": label_counts.most_common(3) if label_counts else [],
                "average_labels_per_item": round(sum(len(ann) if isinstance(ann, list) else 1
                                                    for anns in item_annotations.values()
                                                    for ann in anns) / len(all_annotations), 2)
            })

        elif annotation_type in ["likert", "number", "slider"]:
            # Numeric data - show distribution and statistics
            numeric_values = []
            for value in all_annotations:
                try:
                    if isinstance(value, (int, float)):
                        numeric_values.append(float(value))
                    elif isinstance(value, str) and value.replace('.', '').replace('-', '').isdigit():
                        numeric_values.append(float(value))
                except (ValueError, TypeError):
                    continue

            if numeric_values:
                analysis.update({
                    "visualization_type": "distribution",
                    "data": {
                        "values": numeric_values,
                        "bins": self._create_histogram_bins(numeric_values, scheme),
                        "statistics": {
                            "mean": round(sum(numeric_values) / len(numeric_values), 2),
                            "median": round(statistics.median(numeric_values), 2),
                            "min": min(numeric_values),
                            "max": max(numeric_values),
                            "std": round((sum((x - sum(numeric_values)/len(numeric_values))**2
                                            for x in numeric_values) / len(numeric_values))**0.5, 2)
                        }
                    },
                    "range": scheme.get("min_value", scheme.get("min")),
                    "max": scheme.get("max_value", scheme.get("max"))
                })
            else:
                analysis["error"] = "No valid numeric values found"

        elif annotation_type == "text":
            # Text data - show length distribution and common patterns
            text_lengths = []
            word_counts = []
            common_words = Counter()

            for value in all_annotations:
                if isinstance(value, str) and value.strip():
                    text_lengths.append(len(value))
                    words = value.lower().split()
                    word_counts.append(len(words))
                    common_words.update(words)

            if text_lengths:
                analysis.update({
                    "visualization_type": "text_analysis",
                    "data": {
                        "lengths": text_lengths,
                        "word_counts": word_counts,
                        "common_words": common_words.most_common(10),
                        "statistics": {
                            "avg_length": round(sum(text_lengths) / len(text_lengths), 1),
                            "avg_words": round(sum(word_counts) / len(word_counts), 1),
                            "min_length": min(text_lengths),
                            "max_length": max(text_lengths),
                            "empty_responses": len([v for v in all_annotations
                                                  if not isinstance(v, str) or not v.strip()])
                        }
                    }
                })
            else:
                analysis["error"] = "No valid text responses found"

        elif annotation_type == "span":
            # Span data - show coverage and overlap statistics
            span_counts = []
            total_spans = 0

            for annotations in item_annotations.values():
                if isinstance(annotations, list):
                    for annotation in annotations:
                        if isinstance(annotation, list):
                            span_counts.append(len(annotation))
                            total_spans += len(annotation)

            if span_counts:
                analysis.update({
                    "visualization_type": "span_analysis",
                    "data": {
                        "span_counts": span_counts,
                        "total_spans": total_spans,
                        "statistics": {
                            "avg_spans_per_item": round(sum(span_counts) / len(span_counts), 2),
                            "items_with_spans": len([c for c in span_counts if c > 0]),
                            "max_spans": max(span_counts) if span_counts else 0,
                            "min_spans": min(span_counts) if span_counts else 0
                        }
                    }
                })
            else:
                analysis["error"] = "No valid span annotations found"

        elif annotation_type == "image_annotation":
            analysis.update(self._analyze_geometry(scheme, all_annotations,
                                                   item_annotations))

        else:
            analysis["error"] = f"Unsupported annotation type: {annotation_type}"

        return analysis

    def _analyze_geometry(self, scheme: dict, all_annotations: list,
                          item_annotations: dict) -> dict:
        """
        Summarize drawn annotations for the admin Questions view.

        This view reported "Unsupported annotation type: image_annotation" —
        an admin running an image project could see how many annotations
        existed but nothing about them: not which classes were used, not
        whether the dataset was balanced, not whether annotators agreed.

        The counts are per INSTANCE, not per annotation: an image project's
        interesting quantity is how many objects of each class exist, which a
        histogram over opaque JSON blobs cannot show.
        """
        from potato.server_utils import annotation_values

        scheme_def = {"annotation_type": "image_annotation",
                      "name": scheme.get("name")}

        label_counts = Counter()
        type_counts = Counter()
        per_image_counts = []
        mask_fractions = []

        for stored in all_annotations:
            objects = annotation_values.geometry_objects(scheme_def, stored)
            per_image_counts.append(len(objects))
            for obj in objects:
                if obj.get("label"):
                    label_counts[obj["label"]] += 1
                type_counts[obj.get("type") or "shape"] += 1
                rle = obj.get("rle") or {}
                counts, size = rle.get("counts") or [], rle.get("size") or []
                if counts and len(size) == 2 and size[0] and size[1]:
                    on = sum(counts[1::2])
                    mask_fractions.append(on / (size[0] * size[1]))

        declared = []
        for label in scheme.get("labels", []) or []:
            name = label.get("name") if isinstance(label, dict) else label
            if name:
                declared.append(name)
        # Show declared classes even at zero — a class nobody ever used is the
        # single most actionable thing on this screen.
        ordered = declared + [l for l in label_counts if l not in declared]

        total = sum(label_counts.values())
        result = {
            "visualization_type": "histogram",
            "data": {
                "labels": ordered,
                "counts": [label_counts.get(l, 0) for l in ordered],
                "percentages": [
                    round(label_counts.get(l, 0) / total * 100, 1) if total else 0.0
                    for l in ordered
                ],
            },
            "shape_types": dict(type_counts),
            "total_objects": total,
            "images_annotated": len(per_image_counts),
            "objects_per_image": (
                round(sum(per_image_counts) / len(per_image_counts), 2)
                if per_image_counts else 0.0
            ),
            "empty_images": sum(1 for n in per_image_counts if n == 0),
            "unused_labels": [l for l in declared if not label_counts.get(l)],
        }

        if mask_fractions:
            result["mask_coverage"] = {
                "mean_fraction_of_image": round(sum(mask_fractions) / len(mask_fractions), 4),
                "min": round(min(mask_fractions), 4),
                "max": round(max(mask_fractions), 4),
            }

        agreement = self._geometry_agreement_percent(scheme_def, item_annotations)
        if agreement is not None:
            result["agreement_score"] = agreement

        return result

    def _geometry_agreement_percent(self, scheme_def: dict,
                                    item_annotations: dict) -> Optional[float]:
        """
        Mean pairwise geometry agreement across items, as a percentage.

        The generic ``_calculate_agreement_score`` counts identical values, and
        two annotators never draw byte-identical shapes — so it reported near
        zero agreement for even excellent annotation.
        """
        from potato.server_utils import annotation_values

        scores = []
        for annotations in (item_annotations or {}).values():
            if not isinstance(annotations, list) or len(annotations) < 2:
                continue
            values = [annotation_values.comparable_value(scheme_def, a)
                      for a in annotations]
            for i in range(len(values)):
                for j in range(i + 1, len(values)):
                    d = annotation_values.distance(scheme_def, values[i], values[j])
                    if d is not None:
                        scores.append(1.0 - d)

        return round(sum(scores) / len(scores) * 100, 1) if scores else None

    def _calculate_agreement_score(self, item_annotations: dict) -> float:
        """Calculate agreement score for categorical annotations."""
        if not item_annotations:
            return 0.0

        agreement_scores = []
        for annotations in item_annotations.values():
            if len(annotations) > 1:
                # Calculate percentage of most common annotation
                counter = Counter(annotations)
                most_common_count = counter.most_common(1)[0][1]
                agreement_scores.append(most_common_count / len(annotations))

        return round(sum(agreement_scores) / len(agreement_scores) * 100, 1) if agreement_scores else 0.0

    def _create_histogram_bins(self, values: list, scheme: dict) -> dict:
        """Create histogram bins for numeric data."""
        if not values:
            return {"bins": [], "counts": []}

        # Sliders declare their scale as min_value/max_value; older configs
        # use min/max.
        min_val = float(scheme.get("min_value", scheme.get("min", min(values))))
        max_val = float(scheme.get("max_value", scheme.get("max", max(values))))
        min_val, max_val = min(min_val, min(values)), max(max_val, max(values))
        if max_val == min_val:
            # Every answer is the same number: one bin holds them all.
            return {"bins": [round(min_val, 2), round(max_val, 2)],
                    "counts": [len(values)]}

        # Create 10 bins
        bin_size = (max_val - min_val) / 10
        bins = [min_val + i * bin_size for i in range(11)]
        counts = [0] * 10

        for value in values:
            bin_index = min(int((value - min_val) / bin_size), 9)
            counts[bin_index] += 1

        return {
            "bins": [round(b, 2) for b in bins],
            "counts": counts
        }

    def _get_annotator_timing_data(self, user_id: str) -> Optional[AnnotatorTimingData]:
        """
        Get timing data for a specific annotator.

        Args:
            user_id: The user ID to get timing data for

        Returns:
            AnnotatorTimingData object or None if user not found
        """
        try:
            usm = get_user_state_manager()
            user_state = usm.get_user_state(user_id)

            if not user_state:
                return None

            # Get basic user info
            total_annotations = len(user_state.get_all_annotations())
            phase = str(user_state.get_phase())
            has_assignments = user_state.has_assignments()
            remaining_assignments = user_state.has_remaining_assignments()

            # Calculate timing data
            total_seconds = 0
            instance_times = []

            for instance_id, behavioral_data in user_state.instance_id_to_behavioral_data.items():
                instance_seconds = None
                # Handle both BehavioralData objects and plain dicts
                if hasattr(behavioral_data, 'total_time_ms'):
                    # BehavioralData object (loaded from JSON)
                    if behavioral_data.total_time_ms:
                        instance_seconds = behavioral_data.total_time_ms / 1000.0
                elif isinstance(behavioral_data, dict):
                    # Plain dict (runtime data)
                    if behavioral_data.get("total_time_ms"):
                        instance_seconds = behavioral_data["total_time_ms"] / 1000.0
                    elif behavioral_data.get("time_string"):
                        parsed_time = user_state.parse_time_string(behavioral_data["time_string"])
                        if parsed_time:
                            instance_seconds = parsed_time["total_seconds"]
                if instance_seconds is not None:
                    total_seconds += instance_seconds
                    instance_times.append(instance_seconds)

            # Calculate averages
            average_seconds_per_annotation = total_seconds / total_annotations if total_annotations > 0 else 0
            annotations_per_hour = (total_annotations * 3600) / total_seconds if total_seconds > 0 else 0

            # Get current instance time (if any)
            current_instance_time = None
            current_instance = user_state.get_current_instance()
            if current_instance:
                current_instance_id = current_instance.get_id()
                current_behavioral = user_state.instance_id_to_behavioral_data.get(current_instance_id)
                if current_behavioral:
                    if hasattr(current_behavioral, 'total_time_ms'):
                        if current_behavioral.total_time_ms:
                            current_instance_time = current_behavioral.total_time_ms / 1000.0
                    elif isinstance(current_behavioral, dict):
                        if current_behavioral.get("total_time_ms"):
                            current_instance_time = current_behavioral["total_time_ms"] / 1000.0
                        elif current_behavioral.get("time_string"):
                            parsed_current = user_state.parse_time_string(current_behavioral["time_string"])
                            if parsed_current:
                                current_instance_time = parsed_current["total_seconds"]

            # Estimate last activity (for now, use current time - this could be enhanced)
            last_activity = datetime.datetime.now()

            # NEW: Get annotation history metrics
            performance_metrics = user_state.get_performance_metrics()
            suspicious_analysis = AnnotationHistoryManager.detect_suspicious_activity(
                user_state.get_annotation_history()
            )
            recent_actions = user_state.get_recent_actions(5)  # Last 5 minutes

            # Calculate session duration
            current_session_duration_minutes = None
            if user_state.session_start_time:
                duration = datetime.datetime.now() - user_state.session_start_time
                current_session_duration_minutes = duration.total_seconds() / 60

            # Get training statistics
            training_state = user_state.get_training_state()
            training_completed = training_state.is_passed() if training_state else False
            training_correct_answers = training_state.get_correct_answer_count() if training_state else 0
            training_total_attempts = training_state.get_total_attempts() if training_state else 0
            training_pass_rate = (training_correct_answers / training_total_attempts * 100) if training_total_attempts > 0 else 0
            training_current_question = training_state.get_current_question_index() if training_state else 0
            training_total_questions = len(training_state.get_training_instances()) if training_state else 0

            return AnnotatorTimingData(
                user_id=user_id,
                total_annotations=total_annotations,
                total_seconds=total_seconds,
                average_seconds_per_annotation=average_seconds_per_annotation,
                last_activity=last_activity,
                current_instance_time=current_instance_time,
                annotations_per_hour=annotations_per_hour,
                phase=phase,
                has_assignments=has_assignments,
                remaining_assignments=remaining_assignments,

                # NEW: Annotation history metrics
                total_actions=performance_metrics.get('total_actions', 0),
                average_action_time_ms=performance_metrics.get('average_action_time_ms', 0.0),
                fastest_action_time_ms=performance_metrics.get('fastest_action_time_ms', 0),
                slowest_action_time_ms=performance_metrics.get('slowest_action_time_ms', 0),
                actions_per_minute=performance_metrics.get('actions_per_minute', 0.0),
                suspicious_score=suspicious_analysis.get('suspicious_score'),
                suspicious_level=suspicious_analysis.get('suspicious_level', 'Normal'),
                fast_actions_count=suspicious_analysis.get('fast_actions_count', 0),
                burst_actions_count=suspicious_analysis.get('burst_actions_count', 0),
                session_start_time=user_state.session_start_time,
                current_session_duration_minutes=current_session_duration_minutes,
                recent_actions_count=len(recent_actions),

                # Training metrics
                training_completed=training_completed,
                training_correct_answers=training_correct_answers,
                training_total_attempts=training_total_attempts,
                training_pass_rate=training_pass_rate,
                training_current_question=training_current_question,
                training_total_questions=training_total_questions
            )

        except Exception as e:
            self.logger.error(f"Error getting timing data for user {user_id}: {e}")
            return None

    def _extract_behavioral_total_seconds(self, behavioral_data: Any, user_state=None) -> Optional[float]:
        """Extract total annotation time in seconds from behavioral data objects or legacy dicts."""
        if not behavioral_data:
            return None

        if hasattr(behavioral_data, 'total_time_ms') and behavioral_data.total_time_ms is not None:
            return behavioral_data.total_time_ms / 1000.0

        if isinstance(behavioral_data, dict):
            total_time_ms = behavioral_data.get("total_time_ms")
            if total_time_ms is not None:
                return total_time_ms / 1000.0

            time_string = behavioral_data.get("time_string")
            if time_string and user_state and hasattr(user_state, 'parse_time_string'):
                parsed_time = user_state.parse_time_string(time_string)
                if parsed_time:
                    return parsed_time.get("total_seconds")

        return None

    def _extract_behavioral_ai_count(self, behavioral_data: Any) -> int:
        """Extract AI usage count from behavioral data objects or legacy dicts."""
        if not behavioral_data:
            return 0

        if hasattr(behavioral_data, 'ai_usage'):
            ai_usage = behavioral_data.ai_usage or []
            return len(ai_usage)

        if isinstance(behavioral_data, dict):
            ai_usage = behavioral_data.get("ai_usage", []) or []
            return len(ai_usage)

        return 0

    def _calculate_total_instance_ai(self, instance_id: str) -> int:
        """
        Calculate total AI assistance events for an instance across all users.

        Args:
            instance_id: The instance ID to analyze

        Returns:
            Total number of AI usage events recorded for the instance
        """
        try:
            usm = get_user_state_manager()
            users = get_users()

            total_ai = 0
            for username in users:
                user_state = usm.get_user_state(username)
                if not user_state:
                    continue

                behavioral_data = user_state.instance_id_to_behavioral_data.get(instance_id)
                total_ai += self._extract_behavioral_ai_count(behavioral_data)

            return total_ai

        except Exception as e:
            self.logger.error(f"Error calculating AI statistics for instance {instance_id}: {e}")
            return 0

    def _calculate_average_time_per_annotation(self, instance_id: str) -> Optional[float]:
        """
        Calculate average time per annotation for an instance.

        Args:
            instance_id: The instance ID to analyze

        Returns:
            Average time in seconds or None if no data
        """
        try:
            usm = get_user_state_manager()
            users = get_users()

            total_time = 0
            annotation_count = 0

            for username in users:
                user_state = usm.get_user_state(username)
                if user_state:
                    behavioral_data = user_state.instance_id_to_behavioral_data.get(instance_id)
                    total_seconds = self._extract_behavioral_total_seconds(behavioral_data, user_state)
                    if total_seconds is not None:
                        total_time += total_seconds
                        annotation_count += 1

            return total_time / annotation_count if annotation_count > 0 else None

        except Exception as e:
            self.logger.error(f"Error calculating average time for instance {instance_id}: {e}")
            return None

    def _calculate_completion_percentage(self, user_id: str) -> float:
        """
        Calculate completion percentage for a user.

        Args:
            user_id: The user ID to calculate completion for

        Returns:
            Completion percentage (0-100)
        """
        try:
            usm = get_user_state_manager()
            user_state = usm.get_user_state(user_id)

            if not user_state:
                return 0.0

            total_assignments = user_state.get_assigned_instance_count()
            completed_assignments = len(user_state.get_all_annotations())

            if total_assignments == 0:
                return 0.0

            return (completed_assignments / total_assignments) * 100

        except Exception as e:
            self.logger.error(f"Error calculating completion percentage for user {user_id}: {e}")
            return 0.0

    def _format_seconds(self, seconds: Optional[float]) -> Optional[str]:
        """
        Format seconds into a human-readable string.

        Args:
            seconds: Number of seconds to format

        Returns:
            Formatted time string or None if input is None
        """
        if seconds is None:
            return None

        if seconds < 60:
            return f"{int(seconds)}s"
        elif seconds < 3600:
            minutes = int(seconds // 60)
            remaining_seconds = int(seconds % 60)
            return f"{minutes}m {remaining_seconds}s"
        else:
            hours = int(seconds // 3600)
            remaining_minutes = int((seconds % 3600) // 60)
            return f"{hours}h {remaining_minutes}m"

    def _format_annotation_history(self, actions: List[AnnotationAction], context: str) -> Dict[str, Any]:
        """
        Format annotation history data for API response.

        Args:
            actions: List of annotation actions
            context: Context string (user_id or "all_users")

        Returns:
            Formatted annotation history data
        """
        if not actions:
            return {
                "context": context,
                "total_actions": 0,
                "actions": [],
                "summary": {
                    "action_types": {},
                    "time_distribution": {},
                    "performance_metrics": {}
                }
            }

        # Calculate summary statistics
        action_types = Counter(action.action_type for action in actions)
        time_distribution = self._calculate_time_distribution(actions)
        performance_metrics = AnnotationHistoryManager.calculate_performance_metrics(actions)

        # Format actions for response
        formatted_actions = []
        for action in actions[-100:]:  # Limit to 100 most recent
            formatted_actions.append({
                "action_id": action.action_id,
                "timestamp": action.timestamp.isoformat(),
                "user_id": action.user_id,
                "instance_id": action.instance_id,
                "action_type": action.action_type,
                "schema_name": action.schema_name,
                "label_name": action.label_name,
                "old_value": action.old_value,
                "new_value": action.new_value,
                "span_data": action.span_data,
                "session_id": action.session_id,
                "client_timestamp": action.client_timestamp.isoformat() if action.client_timestamp else None,
                "server_processing_time_ms": action.server_processing_time_ms,
                "metadata": action.metadata
            })

        return {
            "context": context,
            "total_actions": len(actions),
            "actions": formatted_actions,
            "summary": {
                "action_types": dict(action_types),
                "time_distribution": time_distribution,
                "performance_metrics": performance_metrics
            }
        }

    def _calculate_time_distribution(self, actions: List[AnnotationAction]) -> Dict[str, int]:
        """
        Calculate time distribution of actions.

        Args:
            actions: List of annotation actions

        Returns:
            Dictionary with time distribution data
        """
        if not actions:
            return {}

        # Group by hour of day
        hour_distribution = defaultdict(int)
        for action in actions:
            hour = action.timestamp.hour
            hour_distribution[f"{hour:02d}:00"] += 1

        return dict(hour_distribution)

    def get_crowdsourcing_data(self) -> Dict[str, Any]:
        """
        Get crowdsourcing platform statistics (MTurk, Prolific).

        This method analyzes user data to provide statistics about workers
        from crowdsourcing platforms like Amazon Mechanical Turk and Prolific.

        Returns:
            Dict containing crowdsourcing statistics with the following structure:
            - summary: Overall counts of crowdsourcing workers
            - prolific: Prolific-specific statistics
            - mturk: MTurk-specific statistics
            - workers: List of individual worker data
        """
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403

        try:
            from potato.authentication import UserAuthenticator

            usm = get_user_state_manager()
            users = get_users()

            # Initialize counters
            prolific_workers = []
            mturk_workers = []
            other_workers = []

            # Track unique study/HIT IDs
            prolific_study_ids = set()
            mturk_hit_ids = set()

            # Get user authenticator to access stored user data
            try:
                user_auth = UserAuthenticator.get_instance()
                user_data_store = getattr(user_auth.auth_backend, 'user_data', {})
            except (ValueError, AttributeError):
                user_data_store = {}

            for username in users:
                user_state = usm.get_user_state(username)
                if not user_state:
                    continue

                # Get timing data for the user
                timing_data = self._get_annotator_timing_data(username)

                # Get stored user data (from authentication)
                stored_data = user_data_store.get(username, {})

                # Determine platform based on stored data
                prolific_session_id = stored_data.get('prolific_session_id')
                prolific_study_id = stored_data.get('prolific_study_id')
                mturk_assignment_id = stored_data.get('mturk_assignment_id')
                mturk_hit_id = stored_data.get('mturk_hit_id')

                worker_info = {
                    "worker_id": username,
                    "total_annotations": timing_data.total_annotations if timing_data else 0,
                    "phase": timing_data.phase if timing_data else "unknown",
                    "total_seconds": timing_data.total_seconds if timing_data else 0,
                    "annotations_per_hour": timing_data.annotations_per_hour if timing_data else 0,
                    "completion_percentage": self._calculate_completion_percentage(username),
                    "suspicious_level": timing_data.suspicious_level if timing_data else "Normal",
                }

                # The platform the worker arrived through, recorded at arrival.
                # Users registered before that was recorded fall back to which
                # IDs they carry. Never the username: "Paul" is not a Prolific
                # worker and "Alice" is not an MTurk one.
                provider = stored_data.get('crowd_provider')
                # The legacy url_direct provider serves `login.type: prolific`
                # too, so its workers are classified by the IDs they carry.
                if provider in (None, "url_direct"):
                    if mturk_assignment_id or mturk_hit_id:
                        provider = "mturk"
                    elif prolific_session_id or prolific_study_id:
                        provider = "prolific"
                if provider not in ("prolific", "mturk"):
                    provider = None
                worker_info["arrival_provider"] = stored_data.get('crowd_provider')

                # Check for Prolific workers
                if provider == "prolific":
                    worker_info["platform"] = "prolific"
                    worker_info["session_id"] = prolific_session_id
                    worker_info["study_id"] = prolific_study_id
                    prolific_workers.append(worker_info)
                    if prolific_study_id:
                        prolific_study_ids.add(prolific_study_id)

                # Check for MTurk workers
                elif provider == "mturk":
                    worker_info["platform"] = "mturk"
                    worker_info["assignment_id"] = mturk_assignment_id
                    worker_info["hit_id"] = mturk_hit_id
                    mturk_workers.append(worker_info)
                    if mturk_hit_id:
                        mturk_hit_ids.add(mturk_hit_id)

                else:
                    worker_info["platform"] = "other"
                    other_workers.append(worker_info)

            # Calculate summary statistics
            all_workers = prolific_workers + mturk_workers + other_workers

            def calc_stats(workers):
                if not workers:
                    return {
                        "count": 0,
                        "total_annotations": 0,
                        "total_time_seconds": 0,
                        "avg_annotations_per_worker": 0,
                        "avg_time_per_worker_minutes": 0,
                        "completed_count": 0,
                        "in_progress_count": 0,
                    }
                total_annotations = sum(w["total_annotations"] for w in workers)
                total_time = sum(w["total_seconds"] for w in workers)
                # str(UserPhase.DONE) is "done". These compared against
                # "Phase.DONE", which no phase renders as, so both were always 0.
                done, not_started = str(UserPhase.DONE), str(UserPhase.LOGIN)
                completed = len([w for w in workers if w["phase"] == done])
                in_progress = len([w for w in workers
                                   if w["phase"] not in (done, not_started, "unknown")])
                return {
                    "count": len(workers),
                    "total_annotations": total_annotations,
                    "total_time_seconds": total_time,
                    "avg_annotations_per_worker": round(total_annotations / len(workers), 1) if workers else 0,
                    "avg_time_per_worker_minutes": round(total_time / len(workers) / 60, 1) if workers else 0,
                    "completed_count": completed,
                    "in_progress_count": in_progress,
                }

            # Active crowd-provider info (generalized platforms beyond
            # prolific/mturk report through this block)
            provider_info = {}
            try:
                from potato.crowdsourcing import get_crowd_provider
                provider = get_crowd_provider()
                if provider is not None:
                    provider_info = {
                        "name": provider.name,
                        "platform_label": provider.platform_label(),
                    }
                    provider_info.update(provider.admin_summary())
            except Exception as e:
                self.logger.debug(f"Could not collect crowd provider summary: {e}")

            return {
                "summary": {
                    "total_workers": len(all_workers),
                    "prolific_workers": len(prolific_workers),
                    "mturk_workers": len(mturk_workers),
                    "other_workers": len(other_workers),
                    "prolific_studies": len(prolific_study_ids),
                    "mturk_hits": len(mturk_hit_ids),
                },
                "provider": provider_info,
                "prolific": {
                    "stats": calc_stats(prolific_workers),
                    "study_ids": list(prolific_study_ids),
                    "workers": prolific_workers,
                },
                "mturk": {
                    "stats": calc_stats(mturk_workers),
                    "hit_ids": list(mturk_hit_ids),
                    "workers": mturk_workers,
                },
                "other": {
                    "stats": calc_stats(other_workers),
                    "workers": other_workers,
                },
            }

        except Exception as e:
            self.logger.exception("Error getting crowdsourcing data")
            return {"error": "Failed to get crowdsourcing data; see the server log"}, 500


    def _multilabel_agreement(self, valid_items) -> Dict[str, Any]:
        """Agreement for a multi-label schema, the way /admin/iaa measures it.

        Each annotator's answer is a set of labels. Comparing whole sets as
        nominal categories scored {neutrophil, T cell} against {neutrophil} as
        complete disagreement, and Cohen's and Fleiss' kappa on those sets
        reported -0.5 for annotators who agreed on most labels. Krippendorff's
        alpha with MASI distance credits partial overlap, and mean Jaccard is
        the plain overlap; both are the shared helpers /admin/iaa uses.
        """
        from potato.server_utils.iaa import multilabel

        long_rows = []
        sets_by_user: Dict[str, Dict[str, frozenset]] = defaultdict(dict)
        for item_id, annots in valid_items.items():
            for annot in annots:
                labels = frozenset(annot["names"])
                long_rows.append((annot["user"], item_id, labels))
                sets_by_user[annot["user"]][item_id] = labels

        # With min_overlap: 1 an item can have a single annotator. If none has
        # two there is no pair to compare, mean Jaccard is NaN, and jsonify
        # writes a bare NaN that response.json() cannot parse.
        if not any(len(annots) >= 2 for annots in valid_items.values()):
            return {
                "error": "No items with 2+ annotators",
                "items_count": len(valid_items),
            }
        jaccard = multilabel.mean_jaccard(sets_by_user)
        result = {
            "metric_type": "masi",
            "items_evaluated": len(valid_items),
            "total_annotations": len(long_rows),
            "mean_jaccard": round(jaccard, 4) if jaccard == jaccard else None,
            "metric_note": (
                "Multi-label answers are compared as sets: Krippendorff's alpha "
                "with MASI distance, and mean Jaccard overlap. Cohen's and "
                "Fleiss' kappa are not reported because they treat each set "
                "as one category. /admin/iaa has the same measures."
            ),
        }
        if len({labels for _u, _i, labels in long_rows}) < 2:
            result.update({
                "krippendorff_alpha": None,
                "percent_agreement": 1.0,
                "interpretation": "Undefined",
                "note": (
                    "every annotator chose the same labels on every item, so "
                    "chance agreement is 1 and alpha is undefined. Perfect "
                    "agreement, not a failed computation; percent_agreement "
                    "shows it."
                ),
            })
            return result
        alpha_value = multilabel.alpha_masi(long_rows)
        if alpha_value != alpha_value:      # NaN: no pairable answers
            result.update({"krippendorff_alpha": None, "interpretation": "Undefined"})
            return result
        result["krippendorff_alpha"] = round(float(alpha_value), 4)
        result["interpretation"] = self._interpret_alpha(alpha_value)
        return result

    def get_agreement_metrics(self) -> Dict[str, Any]:
        """
        Get inter-annotator agreement metrics using Krippendorff's alpha.

        This leverages the existing agreement.py module for calculations.

        Returns:
            Dict containing agreement metrics by schema and overall
        """
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403

        try:
            import simpledorff
            from simpledorff.metrics import nominal_metric, interval_metric
            import pandas as pd

            from potato.server_utils import annotation_values
            from potato.server_utils.iaa import dispatcher

            agreement_config = config.get("agreement_metrics", {})
            min_overlap = agreement_config.get("min_overlap", 2)

            ism = get_item_state_manager()
            usm = get_user_state_manager()
            annotation_schemes = config.get("annotation_schemes", [])

            # Human raters only, matching the /admin/iaa headline. This report
            # and that one must not disagree about the same study, and a
            # coefficient over a mixed human/machine matrix estimates neither
            # group's reliability -- see potato/annotator_origin.py.
            from potato.annotator_origin import describe, is_machine

            all_users = get_users()
            users = []
            excluded_machines = []
            for username in all_users:
                state = usm.get_user_state(username)
                if state is not None and is_machine(state):
                    excluded_machines.append((username, describe(state)))
                else:
                    users.append(username)

            metrics = {
                "enabled": agreement_config.get("enabled", True),
                # Seconds between the dashboard's automatic reloads of its
                # Agreement panel; 0 when it does not reload on its own.
                "refresh_interval": agreement_refresh_seconds(config),
                "overall": {},
                "by_schema": {},
                "warnings": []
            }

            if excluded_machines:
                metrics["machine_annotators_excluded"] = [
                    {"user_id": uid, "origin": label}
                    for uid, label in excluded_machines
                ]
                metrics["warnings"].append(
                    f"{len(excluded_machines)} declared machine rater(s) are "
                    f"excluded from these figures: "
                    f"{', '.join(uid for uid, _ in excluded_machines)}. "
                    f"See /admin/iaa for the machine-machine and pooled "
                    f"partitions."
                )

            from potato.server_utils.iaa.structured import (
                GENE_MODEL_TYPES, SEGMENT_TYPES, SPATIAL_TYPES, TRACE_TYPES)
            structured = (set(SEGMENT_TYPES) | set(SPATIAL_TYPES) | set(TRACE_TYPES)
                          | set(GENE_MODEL_TYPES))
            for scheme in annotation_schemes:
                schema_name = scheme.get("name", "Unknown")
                annotation_type = scheme.get("annotation_type", "unknown")

                # Steps, segments, regions and 3D objects are not label names.
                # Reduced to names here, every annotator "chose" the scheme
                # itself and agreed perfectly while /admin/iaa, which matches
                # the structures, measured 0.56. Point there instead.
                kind = dispatcher.classify_schema(scheme)
                refused = _not_a_label_answer(scheme, structured)
                if refused is not None:
                    metrics["by_schema"][schema_name] = refused
                    continue

                # Collect annotations per item for this schema
                annotations_by_item = {}

                for item in ism.items():
                    item_id = item.get_id()
                    item_annotations = []

                    for username in users:
                        user_state = usm.get_user_state(username)
                        if not user_state:
                            continue

                        # Get annotations for this item
                        all_annotations = user_state.get_all_annotations()
                        if item_id not in all_annotations:
                            continue

                        instance_annotations = all_annotations[item_id]
                        labels = instance_annotations.get("labels", {})

                        # The answer is the NAME of the label whose stored value
                        # is truthy, not the value: radio stores
                        # {"eligible": True} and likert {"4": "4"}, so reading
                        # the value gave True for every annotator on every
                        # categorical schema -- unanimous agreement whatever
                        # anyone picked. Shared with /admin/iaa and with
                        # adjudication so the two reports cannot disagree about
                        # what a person answered.
                        # Pairwise answers in data order, as /admin/iaa reads
                        # them: under randomize_order the stored letter is the
                        # screen position, which differs per annotator.
                        from potato.server_utils.presentation_order import source_oriented
                        values = source_oriented(
                            [scheme], annotation_values.group_by_schema(labels),
                            user_state.get_presentation_order(item_id)
                            if hasattr(user_state, "get_presentation_order") else {},
                        ).get(schema_name)
                        if not values:
                            continue
                        # None (not a packed type) and [] (packed, no answer,
                        # such as a triage skip) differ: only None falls back.
                        names = dispatcher.packed_answer(scheme, values)
                        if names is None:
                            names = annotation_values.selected_labels(values)
                        if not names:
                            continue

                        # One row per annotator. A multiselect chooses several
                        # names at once; appending them separately gave
                        # simpledorff two rows for the same (item, annotator)
                        # and counted one person as meeting a two-annotator
                        # overlap on their own.
                        item_annotations.append({
                            "user": username,
                            "names": names,
                        })

                    if item_annotations:
                        annotations_by_item[item_id] = item_annotations

                # One shape per SCHEMA, decided by the whole column rather than
                # by each answer's own length. A multiselect where one annotator
                # ticks two boxes and another ticks one produced a tuple beside
                # a string, and simpledorff sorts the class column to build the
                # coincidence matrix: "'<' not supported between instances of
                # 'tuple' and 'str'". That is nearly every real multiselect
                # study, and it fires without needing anyone to disagree.
                #
                # Schemas that only ever hold one answer -- radio, likert --
                # stay scalar, which is what keeps the interval path below
                # working and the reports readable.
                multi_valued = any(
                    len(annot["names"]) > 1
                    for annots in annotations_by_item.values()
                    for annot in annots
                )
                for annots in annotations_by_item.values():
                    for annot in annots:
                        # A list, so the shared normalizer turns EVERY answer in
                        # this schema into a sorted tuple -- single-label ones
                        # included. Handing it an already-made tuple would work
                        # by accident, because the normalizer only unpacks lists
                        # and would stringify the tuple instead.
                        annot["value"] = (list(annot["names"])
                                          if multi_valued else annot["names"][0])

                # Filter items with minimum overlap
                valid_items = {
                    item_id: annots
                    for item_id, annots in annotations_by_item.items()
                    if len(annots) >= min_overlap
                }

                if not valid_items:
                    metrics["by_schema"][schema_name] = {
                        "error": f"No items with {min_overlap}+ annotators",
                        "items_count": len(annotations_by_item)
                    }
                    continue

                if kind == dispatcher.SchemaKind.MULTILABEL:
                    metrics["by_schema"][schema_name] = self._multilabel_agreement(
                        valid_items)
                    continue

                # Format for simpledorff
                try:
                    # An interval metric subtracts the two values, so a rating
                    # has to reach simpledorff as a number. The shared
                    # normalizer stringifies everything, which is right for
                    # nominal comparison and fatal here, so a rating scale
                    # takes its own path.
                    if annotation_type in ["likert", "slider", "number"]:
                        metric_fn = interval_metric
                        metric_name = "interval"
                    else:
                        metric_fn = nominal_metric
                        metric_name = "nominal"

                    fell_back = False
                    if metric_name == "interval":
                        numeric = self._numeric_annotation_values(valid_items)
                        if numeric is None:
                            # A rating scale whose answers are not numbers is a
                            # nominal variable, and reporting nothing at all
                            # helps nobody. Say which measure was used.
                            metric_fn = nominal_metric
                            metric_name = "nominal"
                            fell_back = True

                    reliability_data = []
                    for item_id, annots in valid_items.items():
                        for annot in annots:
                            value = annot["value"]
                            reliability_data.append({
                                "unit": item_id,
                                "annotator": annot["user"],
                                "annotation": (
                                    numeric[(item_id, annot["user"])]
                                    if metric_name == "interval"
                                    else self._normalize_annotation_value(value)
                                ),
                            })

                    df = pd.DataFrame(reliability_data)

                    if len({str(r["annotation"]) for r in reliability_data}) < 2:
                        # One value throughout: expected disagreement is 0, so
                        # alpha and both kappas are 0/0. simpledorff raised
                        # "float division by zero" and the schema came back as
                        # an error, where /admin/iaa reports the same data as
                        # undefined with percent agreement 1.0.
                        metrics["by_schema"][schema_name] = {
                            "krippendorff_alpha": None,
                            "percent_agreement": 1.0,
                            "metric_type": metric_name,
                            "items_evaluated": len(valid_items),
                            "total_annotations": len(reliability_data),
                            "interpretation": "Undefined",
                            "note": (
                                "every annotator gave the same label on every "
                                "item, so chance agreement is 1 and kappa and "
                                "alpha are undefined. Perfect agreement, not a "
                                "failed computation; percent_agreement shows it."
                            ),
                        }
                        if metric_name == "nominal":
                            # The helpers' usual objects with null inside, so a
                            # client reading fleiss_kappa["kappa"] gets None
                            # rather than a TypeError on a bare null.
                            undefined = metrics["by_schema"][schema_name]
                            try:
                                from potato.agreement import (
                                    cohen_kappa_pairwise, fleiss_kappa,
                                )
                                undefined["cohen_kappa"] = cohen_kappa_pairwise(df)
                                undefined["fleiss_kappa"] = fleiss_kappa(df)
                            except Exception:
                                self.logger.exception(f"Error calculating kappas for {schema_name}")
                                undefined["kappa_error"] = "Kappa could not be computed; see the server log"
                        continue

                    # `calculate_krippendorffs_alpha` takes an
                    # experiment-by-annotator TABLE and one metric. The
                    # function that takes a long dataframe and the three column
                    # names is `..._for_df`, which is what every other call
                    # site in the tree uses. Calling the wrong one raised
                    # TypeError on the first statement of this try, so the
                    # kappas below were never reached and every schema came
                    # back as an error string with a 200 -- the whole feature
                    # produced no numbers for anyone who had two annotators,
                    # which is the only condition under which it runs at all.
                    alpha = simpledorff.calculate_krippendorffs_alpha_for_df(
                        df,
                        experiment_col="unit",
                        annotator_col="annotator",
                        class_col="annotation",
                        metric_fn=metric_fn
                    )

                    schema_metrics = {
                        "krippendorff_alpha": round(alpha, 4),
                        "metric_type": metric_name,
                        "items_evaluated": len(valid_items),
                        "total_annotations": len(reliability_data),
                        "interpretation": self._interpret_alpha(alpha)
                    }
                    if fell_back:
                        note = (
                            f"'{schema_name}' is a {annotation_type} scheme but "
                            "its answers are not numbers, so agreement was "
                            "measured nominally rather than on an interval "
                            "scale."
                        )
                        schema_metrics["metric_note"] = note
                        metrics["warnings"].append(note)

                    # Cohen's kappa (pairwise) and Fleiss' kappa apply to
                    # categorical schemas; skip for interval-metric data where
                    # Krippendorff alpha is the appropriate measure.
                    if metric_name == "nominal":
                        try:
                            from potato.agreement import (
                                cohen_kappa_pairwise, fleiss_kappa,
                            )
                            schema_metrics["cohen_kappa"] = cohen_kappa_pairwise(df)
                            schema_metrics["fleiss_kappa"] = fleiss_kappa(df)
                        except Exception as e:
                            self.logger.exception(f"Error calculating kappas for {schema_name}")
                            schema_metrics["kappa_error"] = "Kappa could not be computed; see the server log"

                    metrics["by_schema"][schema_name] = schema_metrics

                except Exception as e:
                    self.logger.exception(f"Error calculating alpha for {schema_name}")
                    metrics["by_schema"][schema_name] = {
                        "error": "Alpha could not be computed; see the server log",
                        "items_count": len(valid_items)
                    }

            # Calculate overall metrics
            alphas = [
                m["krippendorff_alpha"]
                for m in metrics["by_schema"].values()
                if m.get("krippendorff_alpha") is not None
            ]
            if alphas:
                avg_alpha = sum(alphas) / len(alphas)
                metrics["overall"] = {
                    "average_krippendorff_alpha": round(avg_alpha, 4),
                    "schemas_evaluated": len(alphas),
                    "interpretation": self._interpret_alpha(avg_alpha)
                }

                cohen_means = [
                    m["cohen_kappa"]["mean_kappa"]
                    for m in metrics["by_schema"].values()
                    if isinstance(m.get("cohen_kappa"), dict)
                    and m["cohen_kappa"].get("mean_kappa") is not None
                ]
                if cohen_means:
                    metrics["overall"]["average_cohen_kappa"] = round(
                        sum(cohen_means) / len(cohen_means), 4
                    )

                fleiss_values = [
                    m["fleiss_kappa"]["kappa"]
                    for m in metrics["by_schema"].values()
                    if isinstance(m.get("fleiss_kappa"), dict)
                    and m["fleiss_kappa"].get("kappa") is not None
                ]
                if fleiss_values:
                    metrics["overall"]["average_fleiss_kappa"] = round(
                        sum(fleiss_values) / len(fleiss_values), 4
                    )

            return metrics

        except ImportError as e:
            self.logger.error(f"simpledorff not installed: {e}")
            return {
                "enabled": False,
                "error": "simpledorff library not installed. Run: pip install simpledorff"
            }
        except Exception as e:
            self.logger.exception("Error getting agreement metrics")
            return {"error": "Failed to get agreement metrics; see the server log"}, 500

    def _interpret_alpha(self, alpha: float) -> str:
        """Human-readable interpretation of Krippendorff's alpha."""
        if alpha >= 0.8:
            return "Good agreement"
        elif alpha >= 0.67:
            return "Tentative agreement"
        elif alpha >= 0.33:
            return "Low agreement"
        else:
            return "Poor agreement"

    def _numeric_annotation_values(self, valid_items) -> Optional[Dict]:
        """Every answer as a float, or ``None`` if any one of them is not.

        Krippendorff's alpha on an interval metric differences the two values.
        A rating stored as ``"4"`` -- which is what the shared normalizer
        produces, and what a checkbox-flavoured answer looks like too --
        raises ``TypeError`` inside the metric, and the caller reports the
        schema as broken rather than measuring it the other way.
        """
        numeric = {}
        for item_id, annots in valid_items.items():
            for annot in annots:
                value = annot["value"]
                if isinstance(value, bool) or not isinstance(
                        value, (str, int, float)):
                    # A tuple lands here when the schema turned out to be
                    # multi-valued, and a set of labels has no interval
                    # distance -- the caller falls back to nominal.
                    return None
                try:
                    numeric[(item_id, annot["user"])] = float(value)
                except (TypeError, ValueError):
                    return None
        return numeric

    def _normalize_annotation_value(self, value: Any) -> Any:
        """Normalize annotation value for comparison.

        Sets are unpacked whether they arrive as a list or a tuple. Matching
        only ``list`` meant a caller who built the tuple itself fell through to
        ``str(value)`` and got ``"(\'age\', \'meds\')"`` -- one string per
        distinct set, so it compared correctly, sorted correctly and passed its
        tests while doing something nobody wrote down. The first draft of the
        multiselect fix in 00fb6f21 did exactly that, and only an A/B against
        the line it replaced showed the guard was not testing what it claimed.
        """
        if isinstance(value, (list, tuple, set, frozenset)):
            return tuple(sorted(str(v) for v in value))
        elif isinstance(value, bool):
            return str(value).lower()
        return str(value)

    def _normalize_categorical_value(self, value: Any) -> Optional[str]:
        """Normalize categorical annotation values and label definitions into readable strings."""
        if value is None:
            return None

        if isinstance(value, str):
            return value

        if isinstance(value, dict):
            for key in ("name", "label", "value", "id", "text"):
                candidate = value.get(key)
                if isinstance(candidate, str) and candidate:
                    return candidate
            return json.dumps(value, sort_keys=True)

        if isinstance(value, (int, float, bool)):
            return str(value)

        return str(value)

    def get_code_cooccurrence_matrix(self, schema_filter: Optional[str] = None,
                                     min_count: int = 1,
                                     mode: str = "item") -> Dict[str, Any]:
        """
        Compute pairwise code co-occurrence across instances.

        ``mode="item"``: two codes co-occur on an instance when at least one
        annotator applied each to that instance. ``mode="overlap"``: two span
        codes co-occur on an instance when one annotator drew a span of each
        and the two spans overlap on the same field. In both modes a pair
        counts once per instance, however many annotators or spans produced
        it.

        Args:
            schema_filter: If set, restrict to codes belonging to this schema.
            min_count: Skip pairs with co-occurrence below this threshold.
            mode: "item" or "overlap".

        Returns:
            Dict with `codes` (sorted code list), `pairs`
            ({code_a, code_b, count}), `code_counts` (instances carrying each
            code, the denominator for a percentage), `n_instances` and `mode`.
        """
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403
        if mode not in ("item", "overlap"):
            return {"error": "mode must be 'item' or 'overlap'"}, 400
        if mode == "overlap":
            return self._span_overlap_cooccurrence(schema_filter, min_count)

        try:
            ism = get_item_state_manager()
            usm = get_user_state_manager()
            users = get_users()

            codes_per_instance: Dict[str, set] = {}
            for item in ism.items():
                instance_id = item.get_id()
                codes: set = set()
                for username in users:
                    user_state = usm.get_user_state(username)
                    if not user_state:
                        continue
                    all_anns = user_state.get_all_annotations()
                    if instance_id not in all_anns:
                        continue
                    codes |= self._codes_applied(all_anns[instance_id], schema_filter)
                if codes:
                    codes_per_instance[instance_id] = codes

            pair_counts: Dict[Tuple[str, str], int] = {}
            for codes in codes_per_instance.values():
                sorted_codes = sorted(codes)
                for i in range(len(sorted_codes)):
                    for j in range(i + 1, len(sorted_codes)):
                        key = (sorted_codes[i], sorted_codes[j])
                        pair_counts[key] = pair_counts.get(key, 0) + 1

            pairs = [
                {"code_a": a, "code_b": b, "count": c}
                for (a, b), c in pair_counts.items() if c >= min_count
            ]
            pairs.sort(key=lambda x: x["count"], reverse=True)

            all_codes = sorted({
                code for codes in codes_per_instance.values() for code in codes
            })
            code_counts: Dict[str, int] = {}
            for codes in codes_per_instance.values():
                for code in codes:
                    code_counts[code] = code_counts.get(code, 0) + 1

            return {
                "codes": all_codes,
                "pairs": pairs,
                "code_counts": code_counts,
                "n_instances": len(codes_per_instance),
                "n_pairs": len(pairs),
                "schema_filter": schema_filter,
                "min_count": min_count,
                "mode": "item",
            }
        except Exception as e:
            self.logger.exception("Error computing co-occurrence")
            return {"error": "Failed to compute co-occurrence; see the server log"}, 500

    def _span_overlap_cooccurrence(self, schema_filter: Optional[str],
                                   min_count: int) -> Dict[str, Any]:
        """Co-occurrence of span codes whose spans overlap (see
        get_code_cooccurrence_matrix). Overlap is half-open: [0, 5) and
        [5, 9) touch but do not overlap. Spans by different annotators are
        never paired: that is agreement, not co-occurrence."""
        try:
            ism = get_item_state_manager()
            usm = get_user_state_manager()
            users = get_users()
            # A span that names the text field is on the same text as one
            # that names no field.
            text_key = (config.get("item_properties", {}) or {}).get("text_key", "text")
            known = _code_filter()

            pairs_per_instance: Dict[str, set] = {}
            codes_per_instance: Dict[str, set] = {}
            for item in ism.items():
                instance_id = item.get_id()
                pairs: set = set()
                codes: set = set()
                for username in users:
                    user_state = usm.get_user_state(username)
                    if not user_state:
                        continue
                    try:
                        spans = user_state.get_span_annotations(instance_id) or {}
                    except Exception:
                        continue
                    marks = []
                    for span in spans:
                        schema_name = getattr(span, "schema", None)
                        name = getattr(span, "name", None)
                        if not schema_name or not name:
                            continue
                        if schema_filter and schema_name != schema_filter:
                            continue
                        try:
                            start, end = int(span.start), int(span.end)
                        except (TypeError, ValueError, AttributeError):
                            continue
                        if end <= start:
                            continue
                        if not known(schema_name, name):
                            continue
                        code = f"{schema_name}::{name}"
                        codes.add(code)
                        field = getattr(span, "target_field", None) or ""
                        if field == text_key:
                            field = ""
                        marks.append((code, field, start, end))
                    pairs |= _overlapping_code_pairs(marks)
                if codes:
                    codes_per_instance[instance_id] = codes
                if pairs:
                    pairs_per_instance[instance_id] = pairs

            pair_counts: Dict[Tuple[str, str], int] = {}
            for pairs in pairs_per_instance.values():
                for key in pairs:
                    pair_counts[key] = pair_counts.get(key, 0) + 1
            out = [{"code_a": a, "code_b": b, "count": c}
                   for (a, b), c in pair_counts.items() if c >= min_count]
            out.sort(key=lambda x: x["count"], reverse=True)
            code_counts: Dict[str, int] = {}
            for codes in codes_per_instance.values():
                for code in codes:
                    code_counts[code] = code_counts.get(code, 0) + 1
            return {
                "codes": sorted(code_counts),
                "pairs": out,
                "code_counts": code_counts,
                "n_instances": len(codes_per_instance),
                "n_pairs": len(out),
                "schema_filter": schema_filter,
                "min_count": min_count,
                "mode": "overlap",
            }
        except Exception:
            self.logger.exception("Error computing span-overlap co-occurrence")
            return {"error": "Failed to compute co-occurrence; see the server log"}, 500

    def get_code_crosstab(self, attribute_key: str,
                          schema_filter: Optional[str] = None) -> Dict[str, Any]:
        """
        Compute a codes-by-instance-attribute crosstab.

        Each instance contributes one row to the count of (code, attribute_value);
        multiple annotators applying the same code count once per instance.

        Args:
            attribute_key: Name of the item-metadata field to use as the column axis
                (e.g. "site", "condition", "language").
            schema_filter: If set, restrict to codes belonging to this schema.

        Returns:
            Dict with `codes` (row labels), `values` (column labels),
            `cells` ({code, value, count}), and totals.
        """
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403
        if not attribute_key:
            return {"error": "attribute_key is required"}, 400

        try:
            ism = get_item_state_manager()
            usm = get_user_state_manager()
            users = get_users()

            cell_counts: Dict[Tuple[str, str], int] = {}
            values_seen: set = set()
            codes_seen: set = set()
            n_instances_with_attr = 0
            # Instances per attribute value and per code: the denominators
            # for column and row percentages.
            value_totals: Dict[str, int] = {}
            code_totals: Dict[str, int] = {}

            # When the attribute is not on the instance itself, fall
            # back to the case-level attribute (cases group instances by
            # participant/respondent; the attribute may live on the
            # case). No-op for projects that don't use cases.
            cb_task_dir = config.get("task_dir", ".")
            cb_project = config.get("annotation_task_name") or "default"

            for item in ism.items():
                instance_id = item.get_id()
                item_data = self._get_item_data(item)
                attr_value = item_data.get(attribute_key)
                if attr_value is None or attr_value == "":
                    try:
                        from potato.cases import attribute_for_instance
                        attr_value = attribute_for_instance(
                            cb_task_dir, cb_project, instance_id,
                            attribute_key)
                    except Exception:
                        attr_value = None
                if attr_value is None or attr_value == "":
                    continue
                attr_value = str(attr_value)
                values_seen.add(attr_value)
                n_instances_with_attr += 1
                value_totals[attr_value] = value_totals.get(attr_value, 0) + 1

                codes: set = set()
                for username in users:
                    user_state = usm.get_user_state(username)
                    if not user_state:
                        continue
                    all_anns = user_state.get_all_annotations()
                    if instance_id not in all_anns:
                        continue
                    codes |= self._codes_applied(all_anns[instance_id], schema_filter)

                for code in codes:
                    codes_seen.add(code)
                    code_totals[code] = code_totals.get(code, 0) + 1
                    key = (code, attr_value)
                    cell_counts[key] = cell_counts.get(key, 0) + 1

            cells = [
                {"code": code, "value": value, "count": count}
                for (code, value), count in cell_counts.items()
            ]
            cells.sort(key=lambda x: (x["code"], x["value"]))

            return {
                "codes": sorted(codes_seen),
                "values": sorted(values_seen),
                "cells": cells,
                "value_totals": value_totals,
                "code_totals": code_totals,
                "n_instances": n_instances_with_attr,
                "attribute_key": attribute_key,
                "schema_filter": schema_filter,
            }
        except Exception as e:
            self.logger.exception("Error computing crosstab")
            return {"error": "Failed to compute crosstab; see the server log"}, 500

    @staticmethod
    def _schema_for_label_key(label_key) -> str:
        """Extract schema name from a label key in user_state annotations."""
        if hasattr(label_key, "schema"):
            return label_key.schema
        if hasattr(label_key, "get_schema"):
            return label_key.get_schema()
        return str(label_key)

    def _codes_applied(self, instance_anns: dict,
                       schema_filter: Optional[str] = None) -> set:
        """``schema::code`` for every code one annotator applied to one item.

        Labels are ``{Label(schema, name): value}`` and the code is the label
        NAME; the value is the page's own marker ("on", "true", the name
        again). Reading the value merged every code posted as "on" into one
        `themes::on`, and showed a slider's number as a code. Spans are
        ``{SpanAnnotation: value}``, not ``{schema: [dict]}``: iterating them
        as the latter raised on the first span and the endpoint returned 500.
        """
        schema_types = {
            sc.get("name"): sc.get("annotation_type")
            for sc in (config.get("annotation_schemes", []) or [])
            if isinstance(sc, dict)
        }
        from potato.server_utils.annotation_values import group_by_schema

        known = _code_filter()
        codes: set = set()
        # In memory: {Label: value}. MySQL: {schema: {label: value}}.
        for schema_name, by_label in group_by_schema(instance_anns.get("labels") or {}).items():
            if schema_filter and schema_name != schema_filter:
                continue
            if not isinstance(by_label, dict):
                continue
            answer, winner, method = collapse_entries(
                list(by_label.items()), schema=schema_name,
                annotation_type=schema_types.get(schema_name))
            # A selection collapses to its label (answer == winner) or to a
            # list of labels; a number, free text or nothing is not a code.
            if answer is None or not (method == "multi" or
                                      (winner is not None and answer == winner)):
                continue
            for code in (answer if isinstance(answer, list) else [answer]):
                if known(schema_name, code):
                    codes.add(f"{schema_name}::{code}")
        for span, value in (instance_anns.get("spans") or {}).items():
            if isinstance(span, str):
                # MySQL: {schema: {span_name: {...}}}; legacy: {schema: [dicts]}.
                if schema_filter and span != schema_filter:
                    continue
                if isinstance(value, dict):
                    names = list(value)
                else:
                    names = [item.get("label") or item.get("annotation")
                             for item in value or [] if isinstance(item, dict)]
                codes.update(f"{span}::{name}" for name in names
                             if name and known(span, name))
                continue
            schema_name = getattr(span, "schema", None)
            if schema_filter and schema_name != schema_filter:
                continue
            code = getattr(span, "name", None) or (value if isinstance(value, str) else None)
            if schema_name and code and known(schema_name, code):
                codes.add(f"{schema_name}::{code}")
        return codes

    @staticmethod
    def _get_item_data(item) -> dict:
        """Return the raw data dict for an ItemStateManager item."""
        for attr in ("data", "_data", "item_data"):
            data = getattr(item, attr, None)
            if isinstance(data, dict):
                return data
        if hasattr(item, "to_dict"):
            try:
                return item.to_dict()
            except Exception:
                pass
        return {}

    def get_quality_control_data(self) -> Dict[str, Any]:
        """
        Get quality control metrics (attention checks, gold standards, pre-annotation).

        Returns:
            Dict containing quality control metrics
        """
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403

        try:
            qc_manager = get_quality_control_manager()

            if not qc_manager:
                return {
                    "enabled": False,
                    "message": "Quality control not configured"
                }

            metrics = qc_manager.get_quality_metrics()
            return {
                "enabled": True,
                **metrics
            }

        except Exception as e:
            self.logger.exception("Error getting quality control data")
            return {"error": "Failed to get quality control data; see the server log"}, 500

    def get_expertise_data(self) -> Dict[str, Any]:
        """Per-annotator, per-category expertise for the dynamic router.

        Reports the scores AND the counts they were computed from, because a
        score of 1.0 from four agreements and a score of 1.0 that nothing has
        ever disagreed with look identical and mean different things.
        """
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403

        try:
            from potato.expertise_manager import get_expertise_manager

            manager = get_expertise_manager()
            if not manager:
                return {
                    "enabled": False,
                    "message": ("Dynamic category expertise is not enabled "
                                "(category_assignment.dynamic.enabled)"),
                }

            by_user = {}
            for user_id, profile in manager.user_profiles.items():
                by_user[user_id] = {
                    category: {
                        "score": expertise.expertise_score,
                        "agreements": expertise.agreements,
                        "disagreements": expertise.disagreements,
                        "evaluated": expertise.total_evaluated,
                    }
                    for category, expertise in profile.category_expertise.items()
                }

            return {
                "enabled": True,
                "scored_since_boot": manager.total_scored,
                "store_path": manager._store_path,
                "learning_rate": manager.learning_rate,
                "agreement_method": manager.agreement_method.value,
                "update_interval_seconds": manager.update_interval_seconds,
                "min_annotations_for_consensus": manager.min_annotations_for_consensus,
                "base_probability": manager.base_probability,
                "by_user": by_user,
            }

        except Exception as e:
            self.logger.exception("Error getting expertise data")
            return {"error": "Failed to get expertise data; see the server log"}, 500

    def _behavioral_sequence(self, value: Any) -> list:
        """Normalize behavioral list-like values to a safe list."""
        if value is None:
            return []
        if isinstance(value, list):
            return value
        if isinstance(value, tuple):
            return list(value)
        return [value]

    def _behavioral_field(self, payload: Any, field_name: str, default: Any = None) -> Any:
        """Read a field from either a dict or an object used in behavioral analytics."""
        if isinstance(payload, dict):
            return payload.get(field_name, default)
        return getattr(payload, field_name, default)

    def get_throughput_data(self) -> Dict[str, Any]:
        """Items per active hour, time per item and review outcomes (throughput.py)."""
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403
        from potato.annotator_origin import HUMAN, origin_of, parse_machine_annotators
        from potato.throughput import compute_throughput

        usm = get_user_state_manager()
        machines = parse_machine_annotators(config)
        behavior: Dict[str, Dict[str, Any]] = {}
        saved: Dict[str, Any] = {}
        for user in usm.get_user_ids():
            state = usm.get_user_state(user)
            if state is None or user in machines:
                continue
            if origin_of(getattr(state, "origin", None)).get("kind", HUMAN) != HUMAN:
                continue  # machine raters have no working time to report
            try:
                saved[user] = set(state.get_annotated_instance_ids())
            except Exception:  # noqa: BLE001
                continue
            behavior[user] = dict(getattr(state, "instance_id_to_behavioral_data", {}) or {})

        qc_items = set()
        qc = get_quality_control_manager()
        if qc is not None:
            for ids in saved.values():
                qc_items.update(i for i in ids
                                if qc.is_attention_check(i) or qc.is_gold_standard(i))

        transitions = None
        try:
            from potato import review_workflow
            if review_workflow.review_enabled(config):
                db = review_workflow._db(config.get("task_dir", "."))
                rows = db.execute(
                    "SELECT instance_id, from_state, to_state, at FROM review_transitions "
                    "WHERE project = ?", (review_workflow._project(config),)).fetchall()
                transitions = [{"instance_id": r[0], "from_state": r[1], "to_state": r[2], "at": r[3]}
                               for r in rows]
        except Exception as exc:  # noqa: BLE001 - throughput still reports without review
            self.logger.warning("Could not read review transitions: %s", exc)
        return compute_throughput(behavior, saved, transitions, qc_items)

    def get_ai_influence_data(self) -> Dict[str, Any]:
        """Assisted against held-out answers (assist_effect.py) for the admin tab."""
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403
        from potato.assist_effect import assist_effect

        usm = get_user_state_manager()
        states = {uid: usm.get_user_state(uid) for uid in usm.get_user_ids()}
        ism = get_item_state_manager()
        items = {}
        for iid, item in ism.iter_items():
            data = item.get_data() if hasattr(item, "get_data") else None
            if isinstance(data, dict):
                items[iid] = data
        qc = get_quality_control_manager()
        gold = dict(getattr(qc, "gold_labels", {}) or {}) if qc is not None else {}
        return assist_effect(config, states, items, gold)

    def get_assist_arms_data(self) -> Dict[str, Any]:
        """The assistance arms compared per scheme (potato/assist_arms.py)."""
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403
        from potato.ai.decision_assist import get_decision_assist
        from potato.assist_arms import arms_report
        usm = get_user_state_manager()
        states = {uid: usm.get_user_state(uid) for uid in usm.get_user_ids()}
        return arms_report(config, states, get_decision_assist(config))

    def get_reference_monitor_data(self) -> Dict[str, Any]:
        """Each annotator's confident-disagreement rate against the reference
        model (potato/reference_monitor.py). Recomputed after every
        ``every`` new answers, not on each request."""
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403
        from potato.ai.decision_assist import get_decision_assist
        from potato.reference_monitor import report, settings
        assist = get_decision_assist(config)
        if assist is None or not settings(config)["enabled"]:
            return {"enabled": False, "note": "decision_assist.reference_monitor is off"}
        usm = get_user_state_manager()
        states = {uid: usm.get_user_state(uid) for uid in usm.get_user_ids()}
        answered = sum(len(s.get_annotated_instance_ids()) for s in states.values())
        key = answered // max(1, int(settings(config)["every"]))
        cached = getattr(self, "_reference_monitor_cache", None)
        if cached and cached[0] == key:
            return cached[1]
        result = {"enabled": True, "answers": answered, **report(config, states, assist)}
        self._reference_monitor_cache = (key, result)
        return result

    def get_decision_assist_data(self, live: bool = False) -> Dict[str, Any]:
        """The page-level decision model, its calibration gate per scheme and,
        with ``live``, its reliability on unassisted answers
        (potato/ai/decision_assist.py)."""
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403
        from potato.ai.decision_assist import admin_report, get_decision_assist
        assist = get_decision_assist(config)
        if assist is None:
            return {"enabled": False,
                    "note": "decision_assist is off: see docs/ai-intelligence/decision_assist.md"}
        usm = get_user_state_manager()
        states = {uid: usm.get_user_state(uid) for uid in usm.get_user_ids()}
        return {"enabled": True, **admin_report(assist, states, live=live)}

    def get_behavioral_analytics_data(self) -> Dict[str, Any]:
        """
        Get comprehensive behavioral analytics data for all annotators.

        Returns:
            Dict containing behavioral analytics metrics including:
            - Per-user statistics (time, interactions, AI usage)
            - Aggregate statistics
            - Quality indicators
            - AI assistance analysis
        """
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403

        try:
            usm = get_user_state_manager()
            users = get_users()

            user_stats = []
            ai_usage_total = {'requests': 0, 'accepts': 0, 'rejects': 0, 'decision_times': []}
            all_times = []
            interaction_counts = Counter()
            change_sources = Counter()
            total_interactions = 0
            instances_with_interaction_log = 0
            total_changes = 0
            total_ai_requests = 0
            users_with_fast_annotations = 0
            users_with_low_interaction = 0
            users_with_no_changes = 0

            # With interaction_tracking.enabled: false the log holds only item
            # loads, saves and activity marks, and scroll depth is not
            # recorded. Low interaction and no-scroll would then score every
            # annotator as suspicious for ordinary work, so they are unknown
            # and drop out of the score like any other unmeasured rate. The same
            # holds when interaction_tracking.phases leaves out annotation.
            from potato.server_utils.config_module import (
                get_interaction_tracking_config, tracker_active_in_phase)
            ambient_tracked = (
                get_interaction_tracking_config(config).get("enabled", True)
                and tracker_active_in_phase(config, "interaction_tracking",
                                            UserPhase.ANNOTATION, "annotation"))

            for user_id in users:
                user_state = usm.get_user_state(user_id)
                if not user_state:
                    continue

                behavioral_data = user_state.instance_id_to_behavioral_data
                if not behavioral_data:
                    continue

                user_times = []
                user_interactions = 0
                user_changes = 0
                user_ai_requests = 0
                user_ai_accepts = 0
                user_ai_decided = 0
                user_fast_count = 0
                user_low_interaction_count = 0
                user_no_scroll_count = 0
                user_no_change_count = 0
                user_logged_instances = 0

                for instance_id, bd in behavioral_data.items():
                    # 0 means no time was measured (fewer than two events),
                    # not that the annotator took no time. Counting it as a
                    # 0-second answer flagged every such instance as fast.
                    time_ms = self._behavioral_field(bd, 'total_time_ms', 0) or 0
                    if time_ms > 0:
                        time_sec = time_ms / 1000
                        user_times.append(time_sec)
                        all_times.append(time_sec)
                        if time_sec < 5:
                            user_fast_count += 1

                    # Imported or pre-seeded annotations carry their label
                    # changes but no interaction log. Counting those as zero
                    # interactions showed "Interactions 0" beside 48 label
                    # changes and marked every such instance low-interaction,
                    # which inflated the suspicion score of annotators who did
                    # nothing wrong. The tracker records every click and
                    # keydown (interaction_tracker.js), so a label change with
                    # no interaction event at all means no log was kept --
                    # as does a record without the field. Unknown, not zero.
                    raw_interactions = self._behavioral_field(bd, 'interactions', None)
                    interactions = self._behavioral_sequence(raw_interactions)
                    n_changes_here = len(self._behavioral_sequence(
                        self._behavioral_field(bd, 'annotation_changes', [])))
                    user_interactions += len(interactions)
                    total_interactions += len(interactions)
                    has_interaction_log = raw_interactions is not None and not (
                        len(interactions) == 0 and n_changes_here > 0)
                    if has_interaction_log:
                        user_logged_instances += 1
                        instances_with_interaction_log += 1
                        if len(interactions) < 3:
                            user_low_interaction_count += 1

                    for event in interactions:
                        event_type = self._behavioral_field(event, 'event_type', 'unknown')
                        interaction_counts[event_type] += 1

                    # Scroll depth comes from the same tracker, so without an
                    # interaction log it was never measured either.
                    scroll = self._behavioral_field(bd, 'scroll_depth_max', 0) or 0
                    if has_interaction_log and scroll < 25:
                        user_no_scroll_count += 1

                    changes = self._behavioral_sequence(self._behavioral_field(bd, 'annotation_changes', []))
                    user_changes += len(changes)
                    total_changes += len(changes)
                    if len(changes) == 0:
                        user_no_change_count += 1

                    for change in changes:
                        source = self._behavioral_field(change, 'source', 'user')
                        change_sources[source] += 1

                    ai_events = self._behavioral_sequence(self._behavioral_field(bd, 'ai_usage', []))
                    for ai in ai_events:
                        user_ai_requests += 1
                        total_ai_requests += 1
                        ai_usage_total['requests'] += 1

                        # An accepted label can be "0" or "", so test for
                        # presence, not truthiness. No accept and no decision
                        # yet is pending, not a reject.
                        # A saved answer's `decision` outranks the click: a
                        # suggestion taken and then changed before saving is
                        # a reject, and `partial` counts with the rejects.
                        accepted = self._behavioral_field(ai, 'suggestion_accepted', None)
                        decision = self._behavioral_field(ai, 'decision', None)
                        decided = (decision is not None
                                   or self._behavioral_field(ai, 'time_to_decision_ms', None) is not None
                                   or self._behavioral_field(ai, 'final_annotation', None) is not None)
                        took = (decision == 'accepted' if decision is not None
                                else accepted is not None and accepted is not False)
                        if took:
                            user_ai_accepts += 1
                            user_ai_decided += 1
                            ai_usage_total['accepts'] += 1
                        elif decided:
                            user_ai_decided += 1
                            ai_usage_total['rejects'] += 1
                        else:
                            ai_usage_total['pending'] = ai_usage_total.get('pending', 0) + 1

                        decision_time = self._behavioral_field(ai, 'time_to_decision_ms', None)
                        if isinstance(decision_time, (int, float)):
                            ai_usage_total['decision_times'].append(decision_time)

                # An annotator with label changes and not one interaction
                # event anywhere had no tracker running at all; their
                # change-free instances are no evidence of low effort either.
                if user_interactions == 0 and user_changes > 0 and user_logged_instances:
                    instances_with_interaction_log -= user_logged_instances
                    user_logged_instances = 0
                    user_low_interaction_count = 0
                    user_no_scroll_count = 0

                total_instances = len(behavioral_data)
                if total_instances > 0:
                    # Fast rate is over the instances whose time was measured.
                    # With none, it is unknown and drops out of the score,
                    # whose remaining weights are rescaled to sum to 1.
                    fast_rate = (user_fast_count / len(user_times)) if user_times else None
                    # Over the instances that had an interaction log; with
                    # none it is unknown and drops out like fast_rate.
                    if not ambient_tracked:
                        user_low_interaction_count = 0
                        user_no_scroll_count = 0
                    low_interaction_rate = ((user_low_interaction_count / user_logged_instances)
                                            if user_logged_instances and ambient_tracked else None)
                    no_scroll_rate = ((user_no_scroll_count / user_logged_instances)
                                      if user_logged_instances and ambient_tracked else None)
                    no_change_rate = user_no_change_count / total_instances
                    parts = [(fast_rate, 0.3), (low_interaction_rate, 0.35),
                             (no_scroll_rate, 0.2), (no_change_rate, 0.15)]
                    known = [(v, w) for v, w in parts if v is not None]
                    suspicion_score = sum(v * w for v, w in known) / sum(w for _v, w in known)

                    if user_fast_count > 0:
                        users_with_fast_annotations += 1
                    if user_low_interaction_count > 0:
                        users_with_low_interaction += 1
                    if user_no_change_count > 0:
                        users_with_no_changes += 1

                    user_stats.append({
                        'user_id': user_id,
                        'total_instances': total_instances,
                        'total_time_sec': sum(user_times),
                        # None when no instance had a measured time.
                        'avg_time_sec': sum(user_times) / len(user_times) if user_times else None,
                        'min_time_sec': min(user_times) if user_times else None,
                        'max_time_sec': max(user_times) if user_times else None,
                        'total_interactions': user_interactions,
                        'instances_with_interaction_log': user_logged_instances,
                        'avg_interactions': user_interactions / total_instances,
                        'total_changes': user_changes,
                        'avg_changes': user_changes / total_instances,
                        'ai_requests': user_ai_requests,
                        'ai_accepts': user_ai_accepts,
                        'ai_accept_rate': (user_ai_accepts / user_ai_decided) if user_ai_decided > 0 else None,
                        'fast_annotation_rate': fast_rate,
                        'low_interaction_rate': low_interaction_rate,
                        'no_scroll_rate': no_scroll_rate,
                        'no_change_rate': no_change_rate,
                        'suspicion_score': suspicion_score,
                        'quality_flag': 'SUSPICIOUS' if suspicion_score > 0.5 else 'WARNING' if suspicion_score > 0.3 else 'OK'
                    })

            aggregate = {
                'total_users_with_data': len(user_stats),
                'total_instances': sum(u['total_instances'] for u in user_stats),
                'total_time_minutes': sum(u['total_time_sec'] for u in user_stats) / 60,
                'avg_time_per_instance': sum(all_times) / len(all_times) if all_times else 0,
                'median_time_per_instance': statistics.median(all_times) if all_times else None,
            }
            aggregate_stats = {
                'total_users': len(user_stats),
                'total_instances': aggregate['total_instances'],
                'avg_time_per_instance_sec': aggregate['avg_time_per_instance'],
                'total_interactions': total_interactions,
                # How many instances the interaction total is over. 0 means
                # interactions were not recorded, not that nobody clicked.
                'instances_with_interaction_log': instances_with_interaction_log,
                # False: clicks, focus and scroll were not recorded
                # (interaction_tracking.enabled: false), so the per-user
                # low-interaction and no-scroll rates are None.
                'interaction_tracking_enabled': ambient_tracked,
                'total_changes': total_changes,
                'total_ai_requests': total_ai_requests,
            }

            ai_summary = {
                'total_requests': ai_usage_total['requests'],
                'total_accepts': ai_usage_total['accepts'],
                'total_rejects': ai_usage_total['rejects'],
                'total_pending': ai_usage_total.get('pending', 0),
                # Of the suggestions the annotator decided on; pending ones
                # are neither.
                'accept_rate': (ai_usage_total['accepts']
                                / (ai_usage_total['accepts'] + ai_usage_total['rejects'])
                                if ai_usage_total['accepts'] + ai_usage_total['rejects'] else None),
                'avg_decision_time_ms': sum(ai_usage_total['decision_times']) / len(ai_usage_total['decision_times']) if ai_usage_total['decision_times'] else 0
            }

            flagged_users = [u for u in user_stats if u['quality_flag'] == 'SUSPICIOUS']
            warning_users = [u for u in user_stats if u['quality_flag'] == 'WARNING']
            total_users_with_data = len(user_stats)
            quality_summary = {
                'total_flagged': len(flagged_users),
                'total_warnings': len(warning_users),
                'flagged_user_ids': [u['user_id'] for u in flagged_users],
                'warning_user_ids': [u['user_id'] for u in warning_users],
                'high_suspicion_users': len(flagged_users),
                'fast_annotation_rate': (users_with_fast_annotations / total_users_with_data) if total_users_with_data > 0 else 0,
                'low_interaction_rate': (users_with_low_interaction / total_users_with_data) if total_users_with_data > 0 else 0,
                'no_change_rate': (users_with_no_changes / total_users_with_data) if total_users_with_data > 0 else 0,
            }

            return {
                'aggregate': aggregate,
                'aggregate_stats': aggregate_stats,
                'ai_usage': ai_summary,
                'quality_summary': quality_summary,
                'interaction_types': dict(interaction_counts.most_common(20)),
                'change_sources': dict(change_sources),
                'users': sorted(user_stats, key=lambda x: -x['suspicion_score']),
                # Kept as a separate block with its own risk score rather than
                # folded into suspicion_score: those four weights sum to 1.0 and
                # every existing deployment's numbers are calibrated against
                # them, so adding a term would silently reinterpret history.
                'writing_process': _unwrap_admin_result(self.get_writing_process_data()),
                # Same reasoning: its own block and its own risk score, so the
                # drawing-process weights cannot silently reinterpret either of
                # the two scores that already exist.
                'annotation_process': _unwrap_admin_result(
                    self.get_annotation_process_data()),
                # Page-level authenticity paradata: its own block and its own
                # risk score, for the same reason as the two above.
                'authenticity': _unwrap_admin_result(self.get_authenticity_data()),
            }

        except Exception as e:
            self.logger.exception("Error getting behavioral analytics data")
            return {"error": "Failed to get behavioral analytics data; see the server log"}, 500

    #: Weights for writing_process_risk. Deliberately dominated by the two
    #: signals with the least innocent explanation — text arriving from
    #: off-screen, and input that was not user-generated at all. Rhythm and speed
    #: contribute far less because a fast, fluent typist genuinely produces them.
    WRITING_RISK_WEIGHTS = {
        'paste_dominant': 0.30,
        'silent_insertion': 0.30,
        'offscreen_composition': 0.20,
        'synthetic_input': 0.15,
        'transcription_rhythm': 0.03,
        'implausible_speed': 0.02,
    }

    def get_writing_process_data(self) -> Dict[str, Any]:
        """Per-annotator typing-dynamics rollup for the admin dashboard.

        Reads the project's typing-session store. Returns an ``enabled: False``
        stub when keystroke logging is off or nothing has been recorded, so the
        dashboard can hide the panel without special-casing errors.

        ``writing_process_risk`` is the share of a user's sessions that fired
        each flag, weighted by :attr:`WRITING_RISK_WEIGHTS`. It ranks who to look
        at first. It is not evidence, and the per-session flags with their
        evidence are what an adjudicator should actually read.
        """
        # Behavioural measurements of identifiable annotators. Gated like every
        # other admin rollup — this must never be readable without the key.
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403

        try:
            from potato.server_utils.config_module import get_keystroke_logging_config
            ks = get_keystroke_logging_config(config)
        except Exception:
            ks = {"enabled": False}

        if not ks.get("enabled"):
            return {"enabled": False, "reason": "keystroke_logging is not enabled"}

        try:
            from potato import typing_store
            task_dir = config.get("task_dir") or "."
            project = config.get("annotation_task_name") or "potato"
            rollup = typing_store.aggregate_by_user(task_dir, project)
        except Exception as e:
            self.logger.warning(f"Could not read typing sessions: {e}", exc_info=True)
            return {"enabled": True, "error": "Could not read the typing sessions; see the server log", "users": []}

        if not rollup:
            return {"enabled": True, "users": [], "reason": "No typing sessions recorded yet"}

        flag_totals = Counter()
        users = []

        for row in rollup:
            user_id = row["user_id"]
            try:
                sessions = typing_store.sessions_for_user(task_dir, project, user_id)
            except Exception:
                sessions = []

            user_flags = Counter()
            flagged_sessions = []
            for s in sessions:
                verdict = s.get("flags") or {}
                names = verdict.get("flag_names") or []
                for name in names:
                    user_flags[name] += 1
                    flag_totals[name] += 1
                if names:
                    flagged_sessions.append({
                        "session_id": s["id"],
                        "instance_id": s["instance_id"],
                        "schema": s["schema_name"],
                        "label": s["label_name"],
                        "level": verdict.get("level", "review"),
                        "flags": names,
                        # The evidence is the point: an adjudicator should be able
                        # to see the numbers, not just the label.
                        "evidence": {
                            f.get("name"): f.get("evidence")
                            for f in verdict.get("flags", [])
                        },
                        "explanations": [f.get("explanation") for f in verdict.get("flags", [])],
                    })

            n = max(1, len(sessions))
            risk = sum(
                weight * (user_flags.get(flag, 0) / n)
                for flag, weight in self.WRITING_RISK_WEIGHTS.items()
            )

            users.append({
                "user_id": user_id,
                "sessions": row.get("sessions", 0),
                "instances": row.get("instances", 0),
                "chars": row.get("chars") or 0,
                "keystrokes": row.get("keystrokes") or 0,
                "iki_median_ms": round(row.get("iki_median_ms") or 0, 1),
                "iki_log_cv": round(row.get("iki_log_cv") or 0, 4),
                "pause_2s_per_100_chars": round(row.get("pause_2s_per_100_chars") or 0, 3),
                "revision_ratio": round(row.get("revision_ratio") or 0, 4),
                "paste_events": row.get("paste_events") or 0,
                "pasted_char_fraction": round(row.get("pasted_char_fraction") or 0, 4),
                "mean_silent_insert_ratio": round(row.get("mean_silent_insert_ratio") or 0, 4),
                "max_blur_before_insert_ms": row.get("max_blur_before_insert_ms") or 0,
                "untrusted_events": row.get("untrusted_events") or 0,
                "any_virtual_keyboard": row.get("any_virtual_keyboard", False),
                "flag_counts": dict(user_flags),
                "flagged_sessions": flagged_sessions[:25],
                "writing_process_risk": round(risk, 4),
            })

        users.sort(key=lambda u: -u["writing_process_risk"])
        total_sessions = sum(u["sessions"] for u in users)
        flagged_users = [u for u in users if u["flag_counts"]]

        return {
            "enabled": True,
            "fidelity": ks.get("fidelity", "events"),
            "detection_enabled": ks.get("detection", {}).get("enabled", True),
            "calibrated": bool(ks.get("detection", {}).get("calibrate")),
            "users": users,
            "summary": {
                "total_users": len(users),
                "total_sessions": total_sessions,
                "users_with_flags": len(flagged_users),
                "flag_totals": dict(flag_totals),
            },
            # Surfaced in the UI so nobody reads the ranking as an accusation.
            "caveat": (
                "Writing-process flags are evidence for human review, not proof of "
                "misconduct. Fast, fluent typists and annotators on mobile keyboards "
                "can legitimately resemble the patterns these rules look for. Read the "
                "per-session evidence before acting."
            ),
        }

    #: Weights for annotation_process_risk. Dominated by rubber-stamping
    #: because it is the one signal here with a genuinely narrow innocent
    #: explanation: a human cannot inspect a mask boundary in 300ms. Pace
    #: contributes far less, because drawing boxes on obvious objects is
    #: legitimately fast, and never_zoomed almost nothing, because it only
    #: appears alongside another flag in the first place.
    ANNOTATION_RISK_WEIGHTS = {
        'rubber_stamping': 0.70,
        'hasty': 0.25,
        'never_zoomed': 0.05,
    }

    def get_annotation_process_data(self) -> Dict[str, Any]:
        """Per-annotator drawing-dynamics rollup for the admin dashboard.

        The geometry counterpart of :meth:`get_writing_process_data`, reading
        the project's telemetry store. Returns an ``enabled: False`` stub when
        annotation telemetry is off or nothing has been recorded, so the
        dashboard can hide the panel without special-casing errors.

        ``annotation_process_risk`` is the share of a user's sessions that fired
        each flag, weighted by :attr:`ANNOTATION_RISK_WEIGHTS`. It ranks who to
        look at first. It is not evidence, and the per-session flags with their
        notes are what a reviewer should actually read.
        """
        # Behavioural measurements of identifiable annotators. Gated like every
        # other admin rollup — this must never be readable without the key.
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403

        try:
            from potato.server_utils.config_module import (
                get_annotation_telemetry_config)
            at = get_annotation_telemetry_config(config)
        except Exception:
            at = {"enabled": False}

        if not at.get("enabled"):
            return {"enabled": False,
                    "reason": "annotation_telemetry is not enabled"}

        try:
            from potato import annotation_telemetry_store as telemetry_store
            task_dir = config.get("task_dir") or "."
            project = config.get("annotation_task_name") or "potato"
            rollup = telemetry_store.aggregate_by_user(task_dir, project)
        except Exception as e:
            self.logger.warning(f"Could not read telemetry sessions: {e}", exc_info=True)
            return {"enabled": True, "error": "Could not read the telemetry sessions; see the server log", "users": []}

        if not rollup:
            return {"enabled": True, "users": [],
                    "reason": "No drawing sessions recorded yet"}

        flag_totals = Counter()
        users = []

        for row in rollup:
            user_id = row["user_id"]
            try:
                sessions = telemetry_store.sessions_for_user(
                    task_dir, project, user_id)
            except Exception:
                sessions = []

            user_flags = Counter()
            flagged_sessions = []
            for s in sessions:
                verdict = s.get("flags") or {}
                names = verdict.get("flags") or []
                for name in names:
                    user_flags[name] += 1
                    flag_totals[name] += 1
                if names:
                    flagged_sessions.append({
                        "session_id": s["id"],
                        "instance_id": s["instance_id"],
                        "schema": s["schema_name"],
                        "flags": names,
                        # The evidence is the point: a reviewer should be able
                        # to see the numbers, not just the label.
                        "scores": verdict.get("scores") or {},
                        "notes": verdict.get("notes") or {},
                    })

            n = max(1, len(sessions))
            risk = sum(
                weight * (user_flags.get(flag, 0) / n)
                for flag, weight in self.ANNOTATION_RISK_WEIGHTS.items()
            )

            users.append({
                "user_id": user_id,
                "sessions": row.get("sessions", 0),
                "instances": row.get("instances", 0),
                "shapes": row.get("shapes") or 0,
                # Split out because pace is measured over drawn shapes only:
                # an accepted suggestion arrives through the same commit path,
                # so counting it as drawing would flag the annotators who
                # reviewed each one carefully before accepting.
                "shapes_drawn": row.get("shapes_drawn") or 0,
                "shapes_from_ai": row.get("shapes_from_ai") or 0,
                "shapes_edited": row.get("shapes_edited") or 0,
                "strokes": row.get("strokes") or 0,
                "active_ms_per_shape": round(row.get("active_ms_per_shape") or 0, 1),
                "shape_interval_median_ms": round(
                    row.get("shape_interval_median_ms") or 0, 1),
                "revision_ratio": round(row.get("revision_ratio") or 0, 4),
                "max_zoom": round(row.get("max_zoom") or 1.0, 2),
                "zoomed_fraction": round(row.get("zoomed_fraction") or 0, 4),
                "ai_suggested": row.get("ai_suggested") or 0,
                "ai_accepted": row.get("ai_accepted") or 0,
                "ai_accept_rate": round(row.get("ai_accept_rate") or 0, 4),
                "ai_accept_edited_rate": round(
                    row.get("ai_accept_edited_rate") or 0, 4),
                "ai_accept_latency_median_ms": (
                    round(row["ai_accept_latency_median_ms"], 1)
                    if row.get("ai_accept_latency_median_ms") is not None else None
                ),
                "flag_counts": dict(user_flags),
                "flagged_sessions": flagged_sessions[:25],
                "annotation_process_risk": round(risk, 4),
            })

        users.sort(key=lambda u: -u["annotation_process_risk"])
        total_sessions = sum(u["sessions"] for u in users)
        flagged_users = [u for u in users if u["flag_counts"]]

        return {
            "enabled": True,
            "fidelity": at.get("fidelity", "events"),
            "detection_enabled": at.get("detection", {}).get("enabled", True),
            "calibrated": bool(at.get("detection", {}).get("calibrate")),
            "users": users,
            "summary": {
                "total_users": len(users),
                "total_sessions": total_sessions,
                "users_with_flags": len(flagged_users),
                "flag_totals": dict(flag_totals),
            },
            # Surfaced in the UI so nobody reads the ranking as an accusation.
            "caveat": (
                "Drawing-process flags are evidence for human review, not proof "
                "of carelessness. A fast annotator working on obvious objects, "
                "and an annotator whose AI suggestions are genuinely good, both "
                "resemble the patterns these rules look for. Read the "
                "per-session evidence — and look at the suggestions themselves "
                "— before acting."
            ),
        }

    #: Weights for authenticity_risk. Dominated by the two signals that are
    #: hardest to explain innocently -- an automated browser, and copying the
    #: item out and bringing an answer back. Leaving the page and a narrow
    #: window have ordinary explanations (a phone call, a small laptop
    #: arrangement), so they barely move the ranking.
    AUTHENTICITY_RISK_WEIGHTS = {
        'automation': 0.30,
        'copy_then_paste': 0.25,
        'copy_then_away': 0.20,
        'external_paste': 0.08,
        'pointer_teleport': 0.07,
        'synthetic_input': 0.07,
        'item_copied': 0.04,
        'away_from_task': 0.03,
        'split_screen': 0.02,
        'paradata_missing': 0.01,
    }

    def get_authenticity_data(self) -> Dict[str, Any]:
        """Per-annotator authenticity-paradata rollup for the admin dashboard.

        Read from the ``authenticity`` record each item's behavioural data
        carries (see potato/authenticity.py). ``authenticity_risk`` is the share
        of a user's items that fired each flag, weighted by
        :attr:`AUTHENTICITY_RISK_WEIGHTS` -- a ranking of whom to look at first,
        not evidence. The per-item flags and their numbers are the evidence.

        ``paradata_missing`` counts annotated items with no authenticity record
        at all. That is what blocked or modified scripts look like, but it is
        also what every item annotated before the feature was switched on looks
        like, so read it against when the feature was enabled.
        """
        if not self.check_admin_access():
            return {"error": "Admin access required"}, 403

        try:
            from potato.server_utils.config_module import get_authenticity_config
            au = get_authenticity_config(config)
        except Exception:
            au = {"enabled": False}
        if not au.get("enabled"):
            return {"enabled": False, "reason": "authenticity is not enabled"}

        from potato.interaction_tracking import PHASE_PAGE_SENTINEL
        from potato.server_utils.config_module import tracker_active_in_phase
        # With authenticity.phases leaving out annotation, no annotated item
        # has a record by design; counting them as paradata_missing would
        # raise every annotator's risk.
        annotation_tracked = tracker_active_in_phase(
            config, "authenticity", UserPhase.ANNOTATION, "annotation")

        usm = get_user_state_manager()
        flag_totals = Counter()
        users = []
        for user_id in get_users():
            user_state = usm.get_user_state(user_id)
            if not user_state:
                continue
            behavioral = user_state.instance_id_to_behavioral_data or {}

            user_flags = Counter()
            flagged_items = []
            items = 0
            totals = Counter()
            webdriver = False
            recorded_ids = set()
            for instance_id, bd in behavioral.items():
                record = self._behavioral_field(bd, 'authenticity', None) or {}
                summary = record.get('summary') if isinstance(record, dict) else None
                if not summary:
                    continue
                recorded_ids.add(instance_id)
                items += 1
                for key in ('away_events', 'away_ms', 'item_copy_events',
                            'external_paste_events', 'teleport_clicks',
                            'untrusted_events', 'elapsed_ms'):
                    totals[key] += int(summary.get(key) or 0)
                webdriver = webdriver or bool(summary.get('webdriver'))
                verdict = record.get('verdict') or {}
                names = verdict.get('flag_names') or []
                for name in names:
                    user_flags[name] += 1
                    flag_totals[name] += 1
                if names:
                    flagged_items.append({
                        "instance_id": instance_id,
                        "phase_page": instance_id == PHASE_PAGE_SENTINEL,
                        "level": verdict.get('level', 'review'),
                        "flags": names,
                        "evidence": {f.get('name'): f.get('evidence')
                                     for f in verdict.get('flags', [])},
                        "explanations": [f.get('explanation')
                                         for f in verdict.get('flags', [])],
                    })

            try:
                annotated = set(user_state.get_annotated_instance_ids())
            except Exception:
                annotated = set()
            missing = len(annotated - recorded_ids) if annotation_tracked else 0
            if not items and not annotated:
                continue
            if missing:
                user_flags['paradata_missing'] += missing
                flag_totals['paradata_missing'] += missing

            n = max(1, items + missing)
            risk = sum(weight * min(1.0, user_flags.get(flag, 0) / n)
                       for flag, weight in self.AUTHENTICITY_RISK_WEIGHTS.items())
            elapsed = totals['elapsed_ms']
            # Most severe first, so the 25 shown are the ones worth reading.
            flagged_items.sort(key=lambda f: (f['level'] != 'suspect', f['instance_id']))
            users.append({
                "user_id": user_id,
                "items": items,
                "items_without_paradata": missing,
                "away_events": totals['away_events'],
                "away_fraction": round(min(1.0, totals['away_ms'] / elapsed), 4) if elapsed else 0,
                "item_copy_events": totals['item_copy_events'],
                "external_paste_events": totals['external_paste_events'],
                "teleport_clicks": totals['teleport_clicks'],
                "untrusted_events": totals['untrusted_events'],
                "webdriver": webdriver,
                "flag_counts": dict(user_flags),
                "flagged_items": flagged_items[:25],
                "authenticity_risk": round(risk, 4),
            })

        users.sort(key=lambda u: -u["authenticity_risk"])
        return {
            "enabled": True,
            "detection_enabled": au.get("detection", {}).get("enabled", True),
            "users": users,
            "summary": {
                "total_users": len(users),
                "total_items": sum(u["items"] for u in users),
                "users_with_flags": sum(1 for u in users if u["flag_counts"]),
                "flag_totals": dict(flag_totals),
            },
            "caveat": (
                "Authenticity flags are evidence for human review, not proof of AI "
                "use. People leave pages for ordinary reasons, copy text to look up "
                "a word, and work on small screens. Tasks that ask annotators to "
                "consult outside sources will trip the paste and away rules by "
                "design. Read the per-item evidence before acting."
            ),
        }

    def get_adjudication_overview(self) -> Dict[str, Any]:
        """
        Get an overview of adjudication status for the admin dashboard.

        Returns:
            Dict with queue stats, adjudicator stats, error taxonomy,
            guideline flags, disagreement patterns, and similarity stats.
        """
        from potato.adjudication import get_adjudication_manager

        adj_mgr = get_adjudication_manager()
        if not adj_mgr or not adj_mgr.adj_config.enabled:
            return {"enabled": False, "message": "Adjudication not configured"}

        try:
            # Queue stats
            queue_stats = adj_mgr.get_stats()

            # Error taxonomy frequency
            error_counts = Counter()
            guideline_flag_count = 0
            for decision in adj_mgr.decisions.values():
                for tag in decision.error_taxonomy:
                    error_counts[tag] += 1
                if decision.guideline_update_flag:
                    guideline_flag_count += 1

            # Per-adjudicator stats with avg time
            adjudicator_details = {}
            for adj_id, stats in queue_stats.get("adjudicator_stats", {}).items():
                completed = stats.get("completed", 0)
                total_time = stats.get("total_time_ms", 0)
                adjudicator_details[adj_id] = {
                    "completed": completed,
                    "total_time_ms": total_time,
                    "avg_time_ms": (
                        round(total_time / completed) if completed > 0 else 0
                    ),
                }

            # Disagreement patterns
            disagreement_patterns = self._analyze_disagreement_patterns(adj_mgr)

            # Similarity engine stats
            similarity_stats = {}
            if adj_mgr.similarity_engine:
                similarity_stats = adj_mgr.similarity_engine.get_stats()

            return {
                "enabled": True,
                "queue_stats": queue_stats,
                "adjudicator_details": adjudicator_details,
                "error_taxonomy_counts": dict(error_counts.most_common()),
                "guideline_flag_count": guideline_flag_count,
                "disagreement_patterns": disagreement_patterns,
                "similarity_stats": similarity_stats,
            }

        except Exception as e:
            self.logger.exception("Error getting adjudication overview")
            return {"enabled": True, "error": "Failed to get the adjudication overview; see the server log"}

    def _analyze_disagreement_patterns(self, adj_mgr) -> List[Dict[str, Any]]:
        """
        Analyze per-schema disagreement patterns across the queue.

        Returns:
            List of dicts sorted by worst agreement first, with schema name
            and average agreement score.
        """
        from collections import defaultdict

        schema_scores = defaultdict(list)

        for item in adj_mgr.queue.values():
            for schema_name, score in item.agreement_scores.items():
                schema_scores[schema_name].append(score)

        patterns = []
        for schema_name, scores in schema_scores.items():
            avg = sum(scores) / len(scores) if scores else 1.0
            patterns.append({
                "schema": schema_name,
                "avg_agreement": round(avg, 3),
                "num_items": len(scores),
            })

        patterns.sort(key=lambda x: x["avg_agreement"])
        return patterns

    # ========================================================================
    # MACE Competence Estimation
    # ========================================================================

    def get_mace_overview(self) -> Dict[str, Any]:
        """Get MACE competence estimation overview for admin dashboard.

        Returns:
            Dict with competence scores, schema summaries, and config.
        """
        from potato.mace_manager import get_mace_manager

        mace_mgr = get_mace_manager()
        if not mace_mgr or not mace_mgr.mace_config.enabled:
            return {"enabled": False, "message": "MACE not configured"}

        return mace_mgr.get_results_summary()

    def get_mace_predictions(
        self, schema: str, instance_id: str = None
    ) -> Dict[str, Any]:
        """Get MACE predicted labels for a schema, optionally filtered by instance.

        Args:
            schema: Schema name to get predictions for.
            instance_id: Optional specific instance to filter.

        Returns:
            Dict with predictions and entropy data.
        """
        from potato.mace_manager import get_mace_manager

        mace_mgr = get_mace_manager()
        if not mace_mgr or not mace_mgr.mace_config.enabled:
            return {"error": "MACE not configured"}

        return mace_mgr.get_predictions_for_schema(schema, instance_id)

    def _calculate_label_statistics(self, instance_id: str) -> Tuple[Optional[str], float]:
        """
        Calculate most frequent label and disagreement for one instance.

        Single-instance helper. To do this for many instances, use
        :meth:`_build_instance_aggregates` instead — calling this in a loop is
        what made the Instances tab quadratic (see that method's docstring).

        Args:
            instance_id: The instance ID to analyze

        Returns:
            Tuple of (most_frequent_label, disagreement_score)
        """
        try:
            usm = get_user_state_manager()
            users = get_users()

            all_labels = []
            for username in users:
                user_state = usm.get_user_state(username)
                if user_state:
                    # get_label_annotations is an O(1) lookup. get_all_annotations()
                    # rebuilds a dict of every instance this user has touched, which
                    # is the same answer at many times the cost.
                    labels = user_state.get_label_annotations(instance_id) or {}
                    self._collect_label_names(labels, all_labels)

            return self._label_stats_from_names(all_labels)

        except Exception as e:
            self.logger.error(f"Error calculating label statistics for instance {instance_id}: {e}")
            return None, 0.0

    @staticmethod
    def _collect_label_names(labels: Dict[Any, Any], out: List[str]) -> None:
        """Append one display name per stored label onto ``out``.

        A ``Label`` carries the answer in its *name* -- ``sentiment:positive``
        is stored as a Label named "positive" with the value ``True``. Reading
        the value instead yields "True" for every option of every categorical
        schema, so every item looks unanimous and disagreement is always 0.
        That is what this column did until it was keyed on a ``label_name``
        attribute ``Label`` does not have; the accessor is ``get_name()``, which
        is what the Questions tab has always used.

        Anything that is not a Label -- a bare string key, a free-text answer --
        falls back to the string form of its value, which is the best available
        stand-in for an answer with no label identity.
        """
        for label, value in labels.items():
            name = None
            if hasattr(label, 'get_name'):
                name = label.get_name()
            elif hasattr(label, 'label_name'):
                name = label.label_name
            elif hasattr(label, 'name'):
                name = label.name
            out.append(name if name else str(value))

    @staticmethod
    def _collect_labels_by_schema(labels: Dict[Any, Any], out: Dict[str, List[str]]) -> None:
        """Like ``_collect_label_names``, but keeping each label's schema.

        The pooled list answers "which label was most frequent" across every
        schema at once, so one column read ``food`` for one item (a topic) and
        ``positive`` for the next (a sentiment). Kept per schema, the column
        can say which question each answer belongs to.
        """
        for label, value in labels.items():
            schema = label.get_schema() if hasattr(label, "get_schema") else None
            if hasattr(label, "get_name"):
                name = label.get_name()
            else:
                name = getattr(label, "label_name", None) or getattr(label, "name", None)
            out.setdefault(str(schema) if schema else "", []).append(
                name if name else str(value))

    @staticmethod
    def _label_summary_by_schema(by_schema: Dict[str, List[str]]) -> List[Dict[str, Any]]:
        """Modal label per schema, with its count and the number of votes."""
        summary = []
        for schema in sorted(by_schema):
            names = by_schema[schema]
            if not names:
                continue
            label, count = Counter(names).most_common(1)[0]
            summary.append({"schema": schema, "label": label,
                            "count": count, "total": len(names)})
        return summary

    @staticmethod
    def _label_stats_from_names(all_labels: List[str]) -> Tuple[Optional[str], float]:
        """Most frequent label and disagreement from a list of label names.

        Disagreement is the share of annotations that did *not* pick the modal
        label, so 0.0 is unanimity and it rises toward 1 as the votes spread out.
        Ties go to whichever label was seen first, which is why callers must
        accumulate in a stable annotator order.
        """
        if not all_labels:
            return None, 0.0

        label_counts = Counter(all_labels)
        most_frequent_label = label_counts.most_common(1)[0][0]
        total_annotations = len(all_labels)
        most_frequent_count = label_counts[most_frequent_label]
        return most_frequent_label, 1 - (most_frequent_count / total_annotations)

    def _build_instance_aggregates(self) -> Dict[str, Dict[str, Any]]:
        """Per-instance label / timing / AI aggregates, in one pass over annotators.

        The Instances tab needs three statistics for every instance, and the
        single-instance helpers each walk every annotator to produce one of
        them. Called once per instance that is
        ``instances x annotators`` walks, and because the label helper used to
        reach for ``get_all_annotations()`` — which rebuilds a dict of every
        instance a user has annotated — the real cost was quadratic in the
        corpus. Measured before this method existed: 100 ms at 250 items,
        488 ms at 500, 2.9 s at 1000, 15 s at 2000, all with five annotators
        and all to return a single page of 25 rows.

        This inverts the loop. One pass over annotators, each contributing to
        the instances it actually touched, gives a dict every instance can be
        looked up in for free. Cost is proportional to the number of
        annotations that exist rather than to instances squared.

        Annotators are visited in ``get_users()`` order and their labels
        appended in storage order, which is the order the per-instance helper
        used; ties in the modal label therefore resolve the same way.

        Returns:
            ``{instance_id: {"labels": [name, ...], "total_seconds": float,
            "timed_count": int, "ai_count": int}}``, holding only instances
            some annotator has touched.
        """
        usm = get_user_state_manager()
        aggregates: Dict[str, Dict[str, Any]] = {}

        def bucket(instance_id: str) -> Dict[str, Any]:
            entry = aggregates.get(instance_id)
            if entry is None:
                entry = {"labels": [], "labels_by_schema": {}, "total_seconds": 0.0,
                         "timed_count": 0, "ai_count": 0}
                aggregates[instance_id] = entry
            return entry

        for username in get_users():
            user_state = usm.get_user_state(username)
            if not user_state:
                continue

            try:
                annotations = user_state.get_all_annotations() or {}
            except Exception as e:
                self.logger.error(f"Error reading annotations for {username}: {e}")
                annotations = {}

            for instance_id, entry in annotations.items():
                labels = entry.get("labels") if isinstance(entry, dict) else None
                if labels:
                    target = bucket(instance_id)
                    self._collect_label_names(labels, target["labels"])
                    self._collect_labels_by_schema(labels, target["labels_by_schema"])

            behavioral = getattr(user_state, "instance_id_to_behavioral_data", None) or {}
            for instance_id, behavioral_data in behavioral.items():
                if not behavioral_data:
                    continue
                target = bucket(instance_id)
                target["ai_count"] += self._extract_behavioral_ai_count(behavioral_data)
                seconds = self._extract_behavioral_total_seconds(behavioral_data, user_state)
                if seconds is not None:
                    target["total_seconds"] += seconds
                    target["timed_count"] += 1

        return aggregates


# Global instance
admin_dashboard = AdminDashboard()


def agreement_refresh_seconds(cfg) -> int:
    """Seconds between automatic reloads of the dashboard's Agreement panel,
    or 0 for none.

    ``agreement_metrics.refresh_interval`` sets it (the config check holds it
    to 10 or more); ``agreement_metrics.enabled: false`` turns it off.
    """
    block = (cfg or {}).get("agreement_metrics") or {}
    if not isinstance(block, dict) or block.get("enabled", True) is False:
        return 0
    interval = block.get("refresh_interval")
    if isinstance(interval, bool) or not isinstance(interval, int) or interval < 10:
        return 0
    return interval


def _not_a_label_answer(scheme: dict, structured_types) -> "dict | None":
    """What /admin/api/agreement says for a scheme whose answers are not
    label names, or None when it compares them as names.

    Steps, segments, regions, volumes and 3D objects reduced to names gave
    every annotator the scheme itself, so they agreed perfectly while
    /admin/iaa, which matches the structures, measured 0.56. Those point
    there; a type with no measure at all says so.
    """
    from potato.server_utils.iaa import dispatcher
    kind = dispatcher.classify_schema(scheme)
    if kind == dispatcher.SchemaKind.UNSUPPORTED:
        return {"error": "This annotation type has no agreement measure."}
    if scheme.get("annotation_type") in structured_types or kind in (
            dispatcher.SchemaKind.GEOMETRY, dispatcher.SchemaKind.TEMPORAL,
            dispatcher.SchemaKind.SPATIAL, dispatcher.SchemaKind.GROUNDING,
            dispatcher.SchemaKind.EPISODE, dispatcher.SchemaKind.ROLLOUT,
            dispatcher.SchemaKind.CAPTION, dispatcher.SchemaKind.GLOSS,
            dispatcher.SchemaKind.RELATION, dispatcher.SchemaKind.COREFERENCE,
            dispatcher.SchemaKind.EVENT, dispatcher.SchemaKind.VOLUME,
            dispatcher.SchemaKind.SEGMENTS, dispatcher.SchemaKind.TRACE):
        return {"error": "Structured answers (steps, segments, regions, glosses, "
                         "links, chains, events or volumes) are scored in the "
                         "agreement report at /admin/iaa, not here.",
                "see": "/admin/iaa"}
    return None
