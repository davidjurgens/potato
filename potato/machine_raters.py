"""
Write a machine rater's answers into its user state, from outside the browser.

Two callers:

* ``load_declared_predictions`` reads ``machine_annotators.annotators[].
  predictions_file`` at boot, so a panel run elsewhere (three LLM coders with
  a fixed prompt, a set of annotation pipelines) arrives as declared raters
  without anyone signing in as them.
* ``potato.labeling_engine.integration.raters`` writes the current
  predictions of each engine source marked ``machine_annotator: true``.

Both go through ``write_rater_answers``, which owns three rules:

1. **The source is the rater's whole answer on each scheme it covers.** An
   item the source has no answer for on that scheme is cleared, so a file
   with a row removed, or a source whose prompt changed, does not leave a
   stale answer behind. Schemes the source does not cover are left alone.
2. **Both sides are written.** The user state holds the answers; the item
   state's annotator set is what agreement, adjudication and progress read.
   An answer on one side only is the MCP bug of 2026-09 again.
3. **Answers are checked against the scheme** with the same rules an agent
   writing over MCP gets (``mcp_server.answer_shapes``), and stored in the
   shape a browser save produces.
"""

from __future__ import annotations

import logging
import os
import threading
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

#: How many example problems a summary names before it counts the rest.
_EXAMPLES = 5


class RaterWriteSummary(dict):
    """Counts for one rater's write, also logged as one line."""

    def problem(self, message: str) -> None:
        self["problems"] = self.get("problems", 0) + 1
        examples = self.setdefault("examples", [])
        if len(examples) < _EXAMPLES:
            examples.append(message)

    def duplicate(self, message: str) -> None:
        """A second row for a one-answer scheme: kept, not refused."""
        self["duplicates"] = self.get("duplicates", 0) + 1
        examples = self.setdefault("duplicate_examples", [])
        if len(examples) < _EXAMPLES:
            examples.append(message)


def _schemes_by_name(config: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {str(s["name"]): s for s in (config.get("annotation_schemes") or [])
            if isinstance(s, dict) and s.get("name")}


def _annotation_page(usm) -> Optional[str]:
    from potato.phase import UserPhase
    pages = list((getattr(usm, "phase_type_to_name_to_page", {}) or {})
                 .get(UserPhase.ANNOTATION, {}).keys())
    return pages[0] if pages else None


def write_rater_answers(config: Mapping[str, Any], rater_id: str,
                        answers: Mapping[str, Mapping[str, Any]],
                        covered_schemes: Iterable[str],
                        source: str,
                        summary: Optional[RaterWriteSummary] = None
                        ) -> RaterWriteSummary:
    """Make ``rater_id``'s answers on ``covered_schemes`` equal ``answers``.

    ``answers`` is ``{item_id: {scheme: value}}`` with values as an agent
    writes them over MCP (a label, a list of labels, a scale point, text, a
    number). ``source`` names where they came from, for the log line.
    """
    from potato.item_state_management import Label, get_item_state_manager
    from potato.mcp_server.answer_shapes import AnswerError, SEP, answer_to_payload
    from potato.phase import UserPhase
    from potato.user_state_management import get_user_state_manager

    usm = get_user_state_manager()
    ism = get_item_state_manager()
    schemes = _schemes_by_name(config)
    summary = summary if summary is not None else RaterWriteSummary()
    summary.update(rater=rater_id, source=source, written=0, cleared=0,
                   unchanged=0, unknown_items=0)

    covered = []
    for name in dict.fromkeys(str(n) for n in covered_schemes):
        if name in schemes:
            covered.append(name)
        else:
            summary.problem(f"no annotation scheme named {name!r}")
    # A rater written here belongs to its source, so a scheme it holds answers
    # on that the source no longer mentions is covered too: with every row for
    # a scheme deleted, the rater's answers on it are cleared, not kept.
    if usm.has_user(rater_id):
        held = getattr(usm.get_user_state(rater_id),
                       "instance_id_to_label_to_value", {}) or {}
        for container in list(held.values()):
            for label in list(container or {}):
                name = label.get_schema() if isinstance(label, Label) else None
                if name in schemes and name not in covered:
                    covered.append(name)
    if not covered:
        _log(summary, quiet=True)
        return summary

    item_side: List[Tuple[str, bool]] = []
    changed = False
    lock = getattr(usm, "_state_lock", None) or threading.RLock()
    with lock:
        state = usm.get_or_create_user(rater_id)
        if state.get_phase() != UserPhase.ANNOTATION:
            state.advance_to_phase(UserPhase.ANNOTATION, _annotation_page(usm))
            changed = True

        stored = set(getattr(state, "instance_id_to_label_to_value", {}) or {})
        touched = set(answers) | stored
        # Once: get_assigned_instance_ids() copies the set, and calling it per
        # item made a 20k-item rater take seconds under the global state lock.
        assigned = state.get_assigned_instance_ids()
        for item_id in sorted(touched, key=str):
            item_id = str(item_id)
            given = answers.get(item_id) or {}
            if not ism.has_item(item_id):
                if given:
                    summary["unknown_items"] += 1
                continue
            container = state.instance_id_to_label_to_value.get(item_id) or {}
            for scheme_name in covered:
                current = {label.get_name(): v for label, v in container.items()
                           if isinstance(label, Label)
                           and label.get_schema() == scheme_name}
                value = given.get(scheme_name)
                wanted: Dict[str, Any] = {}
                if not (value is None or value == [] or value == ""):
                    try:
                        payload = answer_to_payload(schemes[scheme_name], value)
                    except AnswerError as e:
                        # The message is worded for an agent's `answers`.
                        reason = str(e).replace(f"answers[{scheme_name!r}]",
                                                scheme_name)
                        summary.problem(f"{item_id}: {reason}")
                        payload = {}
                    wanted = {key.partition(SEP)[2]: v for key, v in payload.items()}
                if wanted == current:
                    if wanted:
                        summary["unchanged"] += 1
                    continue
                changed = True
                state.clear_schema_labels(item_id, scheme_name)
                if not wanted:
                    summary["cleared"] += 1
                    continue
                for label_name, stored_value in wanted.items():
                    state.add_label_annotation(item_id, Label(scheme_name, label_name),
                                               stored_value)
                summary["written"] += 1
                container = state.instance_id_to_label_to_value.get(item_id) or {}

            labeled = bool(state.instance_id_to_label_to_value.get(item_id))
            if labeled and item_id not in assigned:
                state.assign_instance(ism.get_item(item_id))
                assigned.add(item_id)
                changed = True
            item_side.append((item_id, labeled))

        if changed:
            usm.save_user_state(state)

    # The item side after the user-state lock is released, under the item
    # manager's own lock: taking one inside the other here could deadlock a
    # request that takes them the other way round. The engine planner calls
    # this from its own thread while requests are served.
    item_lock = getattr(ism, "_lock", None) or threading.RLock()
    with item_lock:
        for item_id, labeled in item_side:
            if labeled:
                ism.register_annotator(item_id, rater_id)
            else:
                ism.unregister_annotator(item_id, rater_id)

    _log(summary, quiet=not changed)
    return summary


def _log(summary: RaterWriteSummary, quiet: bool = False) -> None:
    line = (f"Machine rater {summary['rater']!r} from {summary['source']}: "
            f"{summary['written']} answer(s) written, {summary['cleared']} "
            f"cleared, {summary.get('unchanged', 0)} unchanged")
    if summary.get("unknown_items"):
        line += f", {summary['unknown_items']} item(s) not in this study"
    if summary.get("duplicates"):
        line += (f", {summary['duplicates']} item(s) given two answers for a "
                 f"one-answer scheme, the later row kept, e.g. "
                 + ", ".join(summary["duplicate_examples"]))
    if summary.get("problems"):
        line += (f", {summary['problems']} answer(s) refused, e.g. "
                 + "; ".join(summary["examples"]))
    if summary.get("problems") or summary.get("duplicates"):
        logger.warning(line)
    elif quiet:
        # A planner pass that changed nothing: every pass would say so.
        logger.debug(line)
    else:
        logger.info(line)


def _collect_file_answers(rows: List[Dict[str, Any]], rater_id: str,
                          schemes: Mapping[str, Dict[str, Any]],
                          summary: RaterWriteSummary
                          ) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """``{item: {scheme: value}}`` and the schemes covered, for one rater.

    Rows naming another ``annotator`` belong to another rater in the same
    panel file. Several rows for one multiselect item are its ticked labels;
    for any other scheme a second row is a conflict, and the later row wins.
    """
    from potato.mcp_server.answer_shapes import _kind

    answers: Dict[str, Dict[str, Any]] = defaultdict(dict)
    covered: List[str] = []
    for row in rows:
        owner = row.get("annotator")
        if owner is not None and str(owner).strip() != rater_id:
            continue
        item_id, scheme_name = str(row["id"]), str(row["schema"])
        if scheme_name not in covered:
            covered.append(scheme_name)
        value = row.get("label")
        scheme = schemes.get(scheme_name)
        current = answers[item_id].get(scheme_name)
        if scheme is not None and _kind(scheme) == "choices" and current is not None:
            more = value if isinstance(value, list) else [value]
            answers[item_id][scheme_name] = list(current) + list(more)
            continue
        if current is not None:
            summary.duplicate(f"{item_id} {scheme_name}")
        answers[item_id][scheme_name] = (
            list(value) if isinstance(value, list)
            and scheme is not None and _kind(scheme) == "choices" else value)
    return dict(answers), covered


def load_declared_predictions(config: Mapping[str, Any]) -> List[RaterWriteSummary]:
    """Load every declared machine annotator's ``predictions_file``.

    Called at boot from ``load_all_data`` after ``load_phase_data``, so each
    rater's state goes on the annotation page; it writes the item side
    itself. Runs on every boot, so editing the file and restarting replaces
    the rater's answers.
    """
    from potato.annotator_origin import parse_machine_annotators
    from potato.server_utils.prediction_files import read_prediction_records

    summaries = []
    schemes = _schemes_by_name(config)
    task_dir = config.get("task_dir", ".")
    for rater in parse_machine_annotators(config).values():
        if not rater.predictions_file:
            continue
        path = rater.predictions_file
        if not os.path.isabs(path):
            path = os.path.join(task_dir, path)
        try:
            rows = read_prediction_records(path)
        except (OSError, ValueError) as e:
            logger.error("Machine rater %r: could not read %s: %s",
                         rater.id, rater.predictions_file, e)
            continue
        summary = RaterWriteSummary()
        answers, covered = _collect_file_answers(rows, rater.id, schemes, summary)
        if not covered:
            # Still written: answers it holds from an earlier boot are
            # cleared, since the file is all it has.
            logger.warning("Machine rater %r: %s has no rows for it",
                           rater.id, rater.predictions_file)
        summaries.append(write_rater_answers(
            config, rater.id, answers, covered,
            source=rater.predictions_file, summary=summary))
    return summaries
