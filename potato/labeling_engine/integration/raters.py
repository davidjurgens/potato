"""
Engine sources as machine raters.

A source with ``machine_annotator: true`` gets a user state, under the
source's id, holding its current predictions as answers. The source is then
a rater like any declared machine annotator: its answers carry an LLM or TOOL
badge in the adjudication queue, agreement reports it in the machine
partition, and the export labels its rows.

That makes the engine Potato's own harness for a fixed-prompt panel. Three
``llm`` sources with one ``prompt``, behind a ``jury`` so that each one labels
every item, give three raters whose disagreements go to adjudication.

Only the current version's predictions count. A changed prompt or model is a
new version with no predictions yet, so the rater's answers on that scheme
are cleared until the next pass labels the items again, rather than mixing
answers from two prompts under one name.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import Any, Dict, List

logger = logging.getLogger(__name__)


def flagged_source_ids(app_config: Dict[str, Any]) -> List[str]:
    from potato.annotator_origin import engine_source_annotators
    return [a.id for a in engine_source_annotators(app_config)]


def materialize_machine_raters(engine) -> List[Dict[str, Any]]:
    """Write each flagged source's current predictions into its rater state."""
    from potato.machine_raters import write_rater_answers
    from ..schemes import scheme_specs
    from ..sources.base import SourceError

    summaries = []
    for source_id in flagged_source_ids(engine.app_config):
        cfg = engine.cfg.source(source_id)
        if cfg is None:
            logger.warning("labeling engine: %r is marked machine_annotator but "
                           "is not a configured source", source_id)
            continue
        try:
            source = engine.source(source_id)
        except SourceError as e:
            logger.warning("labeling engine: rater %r not written: %s", source_id, e)
            continue
        answers: Dict[str, Dict[str, Any]] = defaultdict(dict)
        reasons: Dict[str, Dict[str, str]] = defaultdict(dict)
        covered: List[str] = []
        unreadable: List[str] = []
        for spec in scheme_specs(engine.app_config, engine.cfg.schemas):
            if cfg.schemas and spec.name not in cfg.schemas:
                continue
            try:
                if not source.supports(spec):
                    continue
                version_id = source.version(spec).version_id
            except SourceError as e:
                # A source that cannot say its version right now (its prompt
                # file is missing or unreadable) has not changed its answers:
                # its rater keeps them until the source can be read again,
                # rather than losing them, and its queue entries, each pass.
                logger.warning("labeling engine: rater %r keeps its %s answers "
                               "unchanged: %s", source_id, spec.name, e)
                unreadable.append(spec.name)
                continue
            covered.append(spec.name)
            current = engine.store.current_predictions(spec.name, version_id)
            for item_id, prediction in current.items():
                if prediction.status == "ok" and prediction.value is not None:
                    answers[item_id][spec.name] = prediction.value
                    if prediction.reasoning:
                        reasons[item_id][spec.name] = str(prediction.reasoning)
        # Written even with nothing covered: the writer also clears schemes
        # the rater still holds answers on that the source no longer labels.
        summaries.append(write_rater_answers(
            engine.app_config, source_id, dict(answers), covered,
            source=f"labeling engine source {source_id!r}",
            rationales=dict(reasons), keep_schemes=unreadable))
    return summaries


def materialize_quietly(engine) -> None:
    """``materialize_machine_raters`` for a server hook: logs, never raises."""
    if engine is None or not flagged_source_ids(engine.app_config):
        return
    try:
        materialize_machine_raters(engine)
    except Exception:
        logger.exception("labeling engine: writing machine raters failed")
