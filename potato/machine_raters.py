"""
Write a machine rater's answers into its user state, from outside the browser.

Two callers:

* ``load_declared_predictions`` reads ``machine_annotators.annotators[].
  predictions_file`` at boot, so a panel run elsewhere (three LLM coders with
  a fixed prompt, a set of annotation pipelines) arrives as declared raters
  without anyone signing in as them.
* ``potato.labeling_engine.integration.raters`` writes the current
  predictions of each engine source marked ``machine_annotator: true``.
* ``load_human_annotations`` reads ``human_annotations_file``: codes people
  made elsewhere (a spreadsheet from an earlier round), written as those
  people's work. A person's file is not their whole answer, so it only adds
  and replaces; it never clears (``authoritative=False``).

All go through ``write_rater_answers``, which owns three rules:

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
                        summary: Optional[RaterWriteSummary] = None,
                        rationales: Optional[Mapping[str, Mapping[str, str]]] = None,
                        authoritative: bool = True,
                        keep_schemes: Iterable[str] = (),
                        ) -> RaterWriteSummary:
    """Make ``rater_id``'s answers on ``covered_schemes`` equal ``answers``.

    ``answers`` is ``{item_id: {scheme: value}}`` with values as an agent
    writes them over MCP (a label, a list of labels, a scale point, text, a
    number). ``rationales`` is ``{item_id: {scheme: text}}``, the rater's
    explanation, shown to the adjudicator. ``source`` names where they came
    from, for the log line.

    With ``authoritative`` false (a person's imported codes) only the
    (item, scheme) pairs in ``answers`` are written, nothing is cleared, and
    an answer the person has changed in Potato since the last import is kept:
    the file's value is written only into an empty pair, or over the value
    the previous import wrote when the file has changed it. The person also
    keeps their place in the study's phases.

    ``keep_schemes`` are left exactly as they are, even when the rater holds
    answers on them: a source that could not be read this time (a missing
    prompt file) must not have its answers cleared.
    """
    keep = set(keep_schemes)
    rationales = rationales or {}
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
    summary.setdefault("kind", "Machine rater")

    covered = []
    for name in dict.fromkeys(str(n) for n in covered_schemes):
        if name in schemes:
            covered.append(name)
        else:
            summary.problem(f"no annotation scheme named {name!r}")
    # A rater written here belongs to its source, so a scheme it holds answers
    # on that the source no longer mentions is covered too: with every row for
    # a scheme deleted, the rater's answers on it are cleared, not kept.
    if authoritative and usm.has_user(rater_id):
        held = getattr(usm.get_user_state(rater_id),
                       "instance_id_to_label_to_value", {}) or {}
        for container in list(held.values()):
            for label in list(container or {}):
                name = label.get_schema() if isinstance(label, Label) else None
                if name in schemes and name not in covered:
                    covered.append(name)
    covered = [name for name in covered if name not in keep]
    if not covered:
        _log(summary, quiet=True)
        return summary

    item_side: List[Tuple[str, bool]] = []
    changed = False
    lock = getattr(usm, "_state_lock", None) or threading.RLock()
    with lock:
        state = usm.get_or_create_user(rater_id)
        # Labels for items live in the annotation phase's container, so the
        # state is moved there to write them. A machine stays there; a person
        # goes back to where they were, so a coder who later signs in still
        # sees consent, instructions and training.
        restore = None
        if state.get_phase() != UserPhase.ANNOTATION:
            if not authoritative:
                restore = state.get_current_phase_and_page()
            state.advance_to_phase(UserPhase.ANNOTATION, _annotation_page(usm))
            changed = True
        imported = getattr(state, "instance_id_to_imported", None)
        if imported is None:
            imported = {}
            state.instance_id_to_imported = imported

        stored = set(getattr(state, "instance_id_to_label_to_value", {}) or {})
        touched = (set(answers) | stored) if authoritative else set(answers)
        notes = getattr(state, "instance_id_to_rationale", None)
        if notes is None:
            notes = {}
            state.instance_id_to_rationale = notes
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
            explained = rationales.get(item_id) or {}
            for scheme_name in covered:
                if not authoritative and scheme_name not in given:
                    continue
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
                        # A label the scheme cannot hold (a typo in the file)
                        # says nothing about the answer: the pair is left as
                        # it is, as for a source that cannot be read, rather
                        # than cleared.
                        continue
                    wanted = {key.partition(SEP)[2]: v for key, v in payload.items()}
                if not authoritative:
                    # Written into an empty pair, or over what the previous
                    # import wrote when the file now says something else.
                    # Anything else is the person's own answer.
                    last = (imported.get(item_id) or {}).get(scheme_name)
                    if wanted and wanted != last:
                        imported.setdefault(item_id, {})[scheme_name] = wanted
                        changed = True
                    if current and current != last:
                        if current != wanted:
                            summary["kept"] = summary.get("kept", 0) + 1
                        continue
                # The explanation follows the answer: replaced with it, and
                # dropped when the answer is cleared or the source has none.
                # Not reached for a person's own answer, kept above.
                note = explained.get(scheme_name)
                kept = (notes.get(item_id) or {}).get(scheme_name)
                if note != kept:
                    if note:
                        notes.setdefault(item_id, {})[scheme_name] = note
                    elif kept is not None:
                        notes[item_id].pop(scheme_name, None)
                        if not notes[item_id]:
                            notes.pop(item_id)
                    changed = True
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

        if restore is not None:
            state.advance_to_phase(*restore)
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
    line = (f"{summary.get('kind', 'Machine rater')} {summary['rater']!r} "
            f"from {summary['source']}: "
            f"{summary['written']} answer(s) written, {summary['cleared']} "
            f"cleared, {summary.get('unchanged', 0)} unchanged")
    if summary.get("unknown_items"):
        line += f", {summary['unknown_items']} item(s) not in this study"
    if summary.get("kept"):
        line += (f", {summary['kept']} answer(s) changed in Potato since the "
                 f"last import and kept")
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


def _collect_file_answers(rows: List[Dict[str, Any]], rater_id: Optional[str],
                          schemes: Mapping[str, Dict[str, Any]],
                          summary: RaterWriteSummary
                          ) -> Tuple[Dict[str, Dict[str, Any]], List[str],
                                     Dict[str, Dict[str, str]]]:
    """``{item: {scheme: value}}``, the schemes covered, and the rationales.

    Rows naming another ``annotator`` belong to another rater in the same
    panel file (``rater_id`` None takes every row). Several rows for one
    multiselect item are its ticked labels, as is a cell of labels joined by
    ``|``; for any other scheme a second row is a conflict, and the later row
    wins.
    """
    from potato.mcp_server.answer_shapes import _kind

    answers: Dict[str, Dict[str, Any]] = defaultdict(dict)
    rationales: Dict[str, Dict[str, str]] = defaultdict(dict)
    covered: List[str] = []
    for row in rows:
        owner = row.get("annotator")
        if (rater_id is not None and owner is not None
                and str(owner).strip() != rater_id):
            continue
        if row.get("schema") in (None, "None"):
            summary.problem(f"column {row.get('unscoped_column')!r} does not "
                            f"name a scheme; head it coder:scheme")
            continue
        item_id, scheme_name = str(row["id"]), str(row["schema"])
        if scheme_name not in covered:
            covered.append(scheme_name)
        value = row.get("label")
        scheme = schemes.get(scheme_name)
        choices = scheme is not None and _kind(scheme) == "choices"
        if choices and isinstance(value, str) and "|" in value:
            value = [v.strip() for v in value.split("|") if v.strip()]
        note = row.get("rationale", row.get("reasoning"))
        if note:
            rationales[item_id][scheme_name] = str(note)
        current = answers[item_id].get(scheme_name)
        if choices and current is not None:
            more = value if isinstance(value, list) else [value]
            answers[item_id][scheme_name] = list(current) + list(more)
            continue
        if current is not None:
            summary.duplicate(f"{item_id} {scheme_name}")
        answers[item_id][scheme_name] = (
            list(value) if isinstance(value, list) and choices else value)
    return dict(answers), covered, dict(rationales)


def _only_scheme(schemes: Mapping[str, Any]) -> Optional[str]:
    """The scheme a spreadsheet's bare coder columns label, when there is one."""
    return next(iter(schemes)) if len(schemes) == 1 else None


def _resolve(config: Mapping[str, Any], path: str) -> str:
    return path if os.path.isabs(path) else os.path.join(
        config.get("task_dir", "."), path)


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
    for rater in parse_machine_annotators(config).values():
        if not rater.predictions_file:
            continue
        path = _resolve(config, rater.predictions_file)
        try:
            rows = read_prediction_records(path, scheme=_only_scheme(schemes))
        except (OSError, ValueError) as e:
            logger.error("Machine rater %r: could not read %s: %s",
                         rater.id, rater.predictions_file, e)
            continue
        summary = RaterWriteSummary()
        answers, covered, notes = _collect_file_answers(rows, rater.id, schemes,
                                                        summary)
        if not covered:
            # Still written: answers it holds from an earlier boot are
            # cleared, since the file is all it has.
            logger.warning("Machine rater %r: %s has no rows for it",
                           rater.id, rater.predictions_file)
        summaries.append(write_rater_answers(
            config, rater.id, answers, covered,
            source=rater.predictions_file, summary=summary, rationales=notes))
    return summaries


def human_annotation_files(config: Mapping[str, Any]) -> List[str]:
    value = config.get("human_annotations_file")
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str) and v.strip()]
    return []


def _item_fields(limit: int = 20) -> set:
    """Field names of the study's items: a spreadsheet column named like one
    (the text, a title) is item data, not a coder."""
    from potato.item_state_management import get_item_state_manager
    ism = get_item_state_manager()
    fields: set = set()
    for n, item_id in enumerate(ism.get_instance_ids()):
        if n >= limit:
            break
        data = ism.get_item(item_id).get_data()
        if isinstance(data, dict):
            fields.update(str(k) for k in data)
    return fields


def load_human_annotations(config: Mapping[str, Any]) -> List[RaterWriteSummary]:
    """Load ``human_annotations_file``: people's codes made outside Potato.

    Each ``annotator`` in the file becomes that person's saved work, so
    agreement, adjudication and the alternative annotator test can compare
    them with the machine raters. Rows for a declared machine rater are
    refused: a person's codes are not a model's. Called at boot after the
    machine raters load.
    """
    from potato.annotator_origin import parse_machine_annotators
    from potato.server_utils.prediction_files import read_prediction_records

    files = human_annotation_files(config)
    if not files:
        return []
    schemes = _schemes_by_name(config)
    machines = set(parse_machine_annotators(config))
    text_key = (config.get("item_properties") or {}).get("text_key")
    not_coders = _item_fields() | {str(text_key)} | {"text"}
    summaries = []
    for name in files:
        try:
            rows = read_prediction_records(_resolve(config, name),
                                           scheme=_only_scheme(schemes))
        except (OSError, ValueError) as e:
            logger.error("human_annotations_file %s could not be read: %s", name, e)
            continue
        by_person: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        unnamed = 0
        for row in rows:
            person = row.get("annotator")
            if person is None or not str(person).strip():
                unnamed += 1
                continue
            person = str(person).strip()
            if person in not_coders:
                continue
            by_person[person].append(row)
        if unnamed:
            logger.warning("human_annotations_file %s: %d row(s) name no "
                           "annotator and were skipped", name, unnamed)
        for person in sorted(by_person):
            if person in machines:
                logger.warning(
                    "human_annotations_file %s: %r is a declared machine "
                    "annotator; its rows belong in its predictions_file and "
                    "were skipped", name, person)
                continue
            summary = RaterWriteSummary(kind="Annotator")
            answers, covered, notes = _collect_file_answers(
                by_person[person], None, schemes, summary)
            summaries.append(write_rater_answers(
                config, person, answers, covered, source=name, summary=summary,
                rationales=notes, authoritative=False))
    return summaries
