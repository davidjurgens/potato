"""
Schema-to-metric dispatcher and the top-level overlap-IAA report.

The dispatcher inspects a schema's ``annotation_type`` and (where relevant)
its labels block to decide which family of IAA metrics applies, then runs
those metrics across the overlap-sample items that have reached their cap.
"""

from __future__ import annotations

import json
from collections import defaultdict
from enum import Enum
from typing import Any, Dict, Iterable, List, Optional

import logging

from potato.server_utils.iaa import nominal, ordinal, continuous, multilabel, ranking, span, alpha

logger = logging.getLogger(__name__)


class SchemaKind(str, Enum):
    NOMINAL = "nominal"
    ORDINAL = "ordinal"
    CONTINUOUS = "continuous"
    MULTILABEL = "multilabel"
    MATRIX = "matrix"        # several sub-answers under one scheme, keyed by row
    RANKING = "ranking"
    SPAN = "span"
    GEOMETRY = "geometry"    # 2D shapes: boxes, polygons, masks, points
    TEMPORAL = "temporal"    # labelled time ranges: audio and video segments
    EPISODE = "episode"      # robot demonstrations: phases + outcome + reward
    ROLLOUT = "rollout"      # world-model rollouts: break-points + preference
    CAPTION = "caption"      # free text about a region: agreement over meaning
    GROUNDING = "grounding"  # referring expression -> region: detection + where
    SPATIAL = "spatial"      # 3D objects in sensor space, matched by 3D IoU
    VOLUME = "volume"        # 3D label masks on a medical volume: Dice per label
    SEGMENTS = "segments"    # time segments under non-audio/video types
    TRACE = "trace"          # one label per step of an agent trace
    GENE_MODEL = "gene_model"  # gene structures, compared at gffcompare's levels
    GLOSS = "gloss"          # interlinear glossed text: one unit per word
    # Answers made of the spans of the scheme named by `span_schema`, read
    # from the link and event stores and scored in iaa/links.py.
    RELATION = "relation"        # span_link: links between spans
    COREFERENCE = "coreference"  # coreference: chains of mentions
    EVENT = "event"              # event_annotation: trigger + role arguments
    TEXT = "text"            # free-form text, no automatic IAA
    UNSUPPORTED = "unsupported"


_KIND_BY_TYPE = {
    # Nominal (single-label categorical)
    "radio": SchemaKind.NOMINAL,
    "select": SchemaKind.NOMINAL,
    "triage": SchemaKind.NOMINAL,
    # Ordinal. confidence in slider mode is continuous; see classify_schema.
    "likert": SchemaKind.ORDINAL,
    "confidence": SchemaKind.ORDINAL,
    # Continuous. vas stores {<schema>: "73"}: the answer is the value, which
    # the ordinal path never read -- it gathered the key name for everyone.
    "slider": SchemaKind.CONTINUOUS,
    "number": SchemaKind.CONTINUOUS,
    "vas": SchemaKind.CONTINUOUS,
    # Matrix: one scheme, several sub-answers keyed by row or option. Scored
    # as CONTINUOUS these reported zero annotators over zero items (multirate,
    # whose values are label names) or scored only the first sub-answer and
    # called it the scheme (constant_sum, soft_label). See `_aggregate_matrix`.
    "multirate": SchemaKind.MATRIX,
    # {criterion: score}, the multirate shape; it had no kind and was skipped.
    "rubric_eval": SchemaKind.MATRIX,
    "constant_sum": SchemaKind.MATRIX,
    "soft_label": SchemaKind.MATRIX,
    # {"Formal__Informal": "3", ...}: one sub-answer per adjective pair.
    "semantic_differential": SchemaKind.MATRIX,
    # {"range_low": "20", "range_high": "60"}: two numbers.
    "range_slider": SchemaKind.MATRIX,
    # {"<schema>": '{"x": 0.4, "y": -0.2}'}: one point, scored per axis as
    # two interval sub-answers named after the axes (see `_affect_grid_axes`).
    "affect_grid": SchemaKind.MATRIX,
    # Multi-label
    "multiselect": SchemaKind.MULTILABEL,  # may be downgraded to NOMINAL if max=1
    "hierarchical_multiselect": SchemaKind.MULTILABEL,
    "card_sort": SchemaKind.MULTILABEL,
    # Ranking. Only `ranking` stores an order; the other four were classified
    # here by family resemblance rather than by what they store, and none of
    # them holds a ranked sequence:
    #   bws       {"best": "A", "worst": "C"}   two nominal sub-answers
    #   pairwise  {"selection": "A"}            one nominal choice (binary mode)
    #             {"scale_value": -2}           one number (scale mode)
    #             {"<dim>": "A", ...}           nominal per dimension
    #   conjoint  {"<schema>": "2"}             one nominal choice
    # `classify_schema` sends each to the kind matching its stored shape.
    "ranking": SchemaKind.RANKING,
    "bws": SchemaKind.MATRIX,
    "best_worst_scaling": SchemaKind.MATRIX,
    "pairwise": SchemaKind.NOMINAL,   # mode-dependent; see classify_schema
    "conjoint": SchemaKind.NOMINAL,
    # Span
    "span": SchemaKind.SPAN,
    "error_span": SchemaKind.SPAN,
    "extractive_qa": SchemaKind.SPAN,
    "tree_annotation": SchemaKind.SPAN,
    # Links, chains and events over the spans of `span_schema`. As SPAN they
    # were looked for among spans saved under their own name, where there are
    # none, and never scored.
    "span_link": SchemaKind.RELATION,
    "coreference": SchemaKind.COREFERENCE,
    "event_annotation": SchemaKind.EVENT,
    # Text
    # `text` is the type name the schema registry uses for a free-text box;
    # `textbox` alone left every real one UNSUPPORTED.
    "text": SchemaKind.TEXT,
    "textbox": SchemaKind.TEXT,
    "text_edit": SchemaKind.TEXT,
    # Geometry / temporal (stored as a JSON blob under a single ``_data`` key)
    "image_annotation": SchemaKind.GEOMETRY,
    "audio_annotation": SchemaKind.TEMPORAL,
    "video_annotation": SchemaKind.TEMPORAL,
    "episode_annotation": SchemaKind.EPISODE,
    "rollout_evaluation": SchemaKind.ROLLOUT,
    "region_caption": SchemaKind.CAPTION,
    "grounding_eval": SchemaKind.GROUNDING,
    # Read by iaa/structured.py. temporal_grounding and tiered_annotation
    # store {"segments": [...]} like audio/video, but under type names the
    # TEMPORAL reader does not recognize, so that path found nothing.
    "spatial_annotation": SchemaKind.SPATIAL,
    "gene_model": SchemaKind.GENE_MODEL,
    "volume_annotation": SchemaKind.VOLUME,
    "temporal_grounding": SchemaKind.SEGMENTS,
    "tiered_annotation": SchemaKind.SEGMENTS,
    "process_reward": SchemaKind.TRACE,
    "trajectory_eval": SchemaKind.TRACE,
    "tool_call_review": SchemaKind.TRACE,
    "failure_attribution": SchemaKind.TRACE,
    "gui_trajectory": SchemaKind.TRACE,
    # One JSON blob per item; scored line by line in iaa/glossing.py.
    "interlinear_gloss": SchemaKind.GLOSS,
    # Skipped
    "pure_display": SchemaKind.UNSUPPORTED,
    # Events across a document cluster, in a shared registry file outside
    # the per-annotator answers; nothing here compares them.
    "multi_document_event": SchemaKind.UNSUPPORTED,
    "video": SchemaKind.UNSUPPORTED,
}


def classify_schema(scheme: Dict[str, Any]) -> SchemaKind:
    """Classify a schema definition into an IAA-relevant kind."""
    atype = (scheme.get("annotation_type") or "").strip().lower()
    kind = _KIND_BY_TYPE.get(atype, SchemaKind.UNSUPPORTED)
    # A multi-label schema capped at one choice is nominal, and scoring it with
    # a set-valued metric would understate agreement. The cap was previously
    # only honored for `annotation_type: multiselect`, which accepts neither
    # key — `max_selections` belongs to hierarchical_multiselect, so the
    # downgrade could never fire. Gate on the kind alone.
    if kind == SchemaKind.MULTILABEL:
        max_choices = scheme.get("max_choices") or scheme.get("max_selections")
        if max_choices == 1:
            return SchemaKind.NOMINAL
    # confidence's slider mode stores {"confidence_level": "70"}; its likert
    # mode stores the level as the label name, like likert.
    if atype == "confidence" and scheme.get("scale_type") == "slider":
        return SchemaKind.CONTINUOUS
    # pairwise renders three different widgets under one type name and stores a
    # different shape for each, so the type alone cannot decide the measure.
    if atype == "pairwise":
        mode = _pairwise_mode(scheme)
        if mode == "scale":
            return SchemaKind.CONTINUOUS
        if mode == "multi_dimension":
            return SchemaKind.MATRIX
        return SchemaKind.NOMINAL
    return kind


def metrics_for_schema(scheme: Dict[str, Any],
                       kind: Optional[Any] = None) -> List[str]:
    """Return human-readable names of metrics that apply to ``scheme``.

    Pass ``kind`` when the caller already has the classification the report was
    computed with. A report row carries only ``annotation_type`` and ``name``,
    and for ``pairwise`` that is not enough -- the widget's ``mode`` decides
    the measure, so reclassifying from the type alone would list the wrong
    columns for two of its three modes.
    """
    if kind is not None:
        try:
            kind = SchemaKind(kind)
        except ValueError:
            kind = None
    if kind is None:
        kind = classify_schema(scheme)
    table = {
        SchemaKind.NOMINAL: ["percent_agreement", "cohen_kappa", "fleiss_kappa", "alpha_nominal"],
        SchemaKind.ORDINAL: ["weighted_kappa_linear", "weighted_kappa_quadratic", "spearman_rho", "alpha_ordinal"],
        SchemaKind.CONTINUOUS: ["pearson_r", "mae", "rmse", "alpha_interval", "icc_2_k"],
        SchemaKind.MULTILABEL: ["mean_jaccard", "alpha_masi"],
        # Per sub-answer, plus a pooled number over every (item, row) pair.
        # The pooled one is the headline; the per-row ones are what tells an
        # author which of ten rows their annotators actually disagreed about,
        # and that is the reason to prefer this widget over ten likerts.
        # Which of the three scales a given scheme lands on is decided from the
        # stored values (see `_aggregate_matrix`), so all three appear here.
        SchemaKind.MATRIX: [
            "pooled.alpha_ordinal", "pooled.weighted_kappa_linear",
            "pooled.alpha_interval", "pooled.icc_2_k",
            "pooled.alpha_nominal", "pooled.fleiss_kappa",
            "<row>.alpha_ordinal", "<row>.alpha_interval",
            "<row>.alpha_nominal",
        ],
        SchemaKind.RANKING: ["kendall_tau", "spearman_footrule"],
        SchemaKind.SPATIAL: ["mean_agreement", "mean_object_count_diff",
                             # Sequences only: identity over tracks.
                             "identity.mota", "identity.idf1", "identity.id_switches"],
        SchemaKind.VOLUME: ["mean_dice", "dice_by_label.<label>"],
        SchemaKind.SEGMENTS: ["mean_agreement", "mean_object_count_diff"],
        SchemaKind.TRACE: ["alpha_nominal", "cohen_kappa", "percent_agreement"],
        # Mean pairwise F1 at each gffcompare level; transcript level is the
        # headline, gene_presence the gene / no-gene question.
        SchemaKind.GENE_MODEL: ["mean_agreement", "gene_presence", "<level>_f1"],
        # One group per line of the analysis: a low segmentation alpha and a
        # low gloss alpha are different problems.
        SchemaKind.GLOSS: [
            "segmentation.alpha", "segmentation.percent_agreement",
            "gloss.alpha", "gloss.percent_agreement",
            "morpheme_gloss.alpha", "morpheme_gloss.percent_agreement",
            "tier_<tier>.alpha", "tier_<tier>.percent_agreement",
        ],
        SchemaKind.SPAN: [
            "token_level_kappa", "span_f1_exact", "span_f1_partial",
            "positional_alpha", "gamma_mathet",
        ],
        # Mean pairwise F1, the training metrics (training/structured_metrics.py).
        SchemaKind.RELATION: ["link_f1", "mention_f1"],
        SchemaKind.COREFERENCE: ["conll_f1", "muc_f1", "b3_f1", "ceafe_f1"],
        SchemaKind.EVENT: ["trigger_f1", "argument_f1"],
        SchemaKind.GEOMETRY: [
            "mean_agreement", "mean_matched_iou", "detection_f1",
            "mean_object_count_diff",
            # Chance-corrected, and the ones to quote in a paper.
            "sigma", "ks", "detection_alpha", "classification_alpha",
        ],
        SchemaKind.TEMPORAL: [
            "mean_agreement", "mean_matched_iou", "detection_f1",
            "mean_object_count_diff",
            # Video tracks only.
            "identity.mota", "identity.idf1", "identity.id_switches",
        ],
        # Three groups rather than a flat list, because an episode annotation
        # is three different kinds of answer and blending them would hide which
        # one the annotators disagreed about -- and they have different fixes.
        SchemaKind.EPISODE: [
            "phases.mean_agreement", "phases.mean_matched_iou",
            "phases.detection_f1",
            "outcome.outcome_alpha",
            "reward.reward_icc", "reward.reward_pearson_r",
            "reward.reward_coverage",
        ],
        # Four groups, and a tolerance sweep behind them. Reporting one number
        # would hide which of "does it break", "when", "why" and "how badly"
        # the annotators disagreed about, and every one of them depends on the
        # tolerance window the sweep varies.
        SchemaKind.ROLLOUT: [
            "detection.alpha", "localization.mean_offset",
            "localization.sigma", "localization.ks",
            "category.alpha", "severity.alpha",
            "preference.alpha", "counterfactual.alpha",
            "coverage.answered_fraction",
        ],
        # Alpha plus the RAW mean distance, because alpha is chance-corrected
        # and this is not: a corpus whose captions are all near-identical can
        # have an undefined or negative alpha alongside excellent raw
        # agreement, and only the pair explains what happened.
        SchemaKind.CAPTION: [
            "alpha", "mean_pairwise_distance",
            "matching.n_matched_regions", "matching.n_unmatched_regions",
        ],
        # Three groups, because "is it there", "where is it" and "did anyone
        # answer" are separate findings with separate fixes: a low detection
        # alpha means the expression is ambiguous, a low localization score
        # means the drawing is sloppy, and low coverage means neither number
        # rests on much. `pointing` appears only for `region_type: point`,
        # where IoU is meaningless and distance replaces it.
        SchemaKind.GROUNDING: [
            "detection.alpha", "detection.percent_agreement",
            "localization.mean_iou", "localization.median_iou",
            "pointing.mean_pairwise_distance",
            "coverage.answered_fraction",
        ],
        SchemaKind.TEXT: [],
        SchemaKind.UNSUPPORTED: [],
    }
    return list(table[kind])


# ---------------------------------------------------------------------------
# Data extraction from Potato's per-user annotation structures
# ---------------------------------------------------------------------------

def _label_value(label) -> Any:
    """Extract a comparable value from a Label object (or dict)."""
    if isinstance(label, dict):
        return label.get("name") or label.get("value")
    return getattr(label, "name", None) or getattr(label, "value", None)


def _schema_values(ustate, instance_id: str, schema_name: str, scheme=None):
    """
    ``{label_name: value}`` for one schema on one item, or ``None``.

    ``get_label_annotations`` returns the *flat* ``{Label: value}`` container,
    not a mapping keyed by schema name. Regrouping is shared with adjudication
    via :func:`annotation_values.user_values` so the two cannot drift, and so a
    pairwise answer is compared by the data's letter, not the screen's.
    """
    from potato.server_utils import annotation_values

    if not ustate.get_label_annotations(instance_id):
        return None
    schemes = [scheme] if scheme else None
    return annotation_values.user_values(ustate, instance_id, schemes).get(schema_name)


def _gather_labels(
    instance_ids: Iterable[str],
    user_states: Dict[str, Any],
    schema_name: str,
    numeric: bool = False,
    scheme: Optional[Dict[str, Any]] = None,
    nothing_as_empty: bool = False,
):
    """
    Per item, return {user_id: [values]} for one schema.

    ``nothing_as_empty``: an annotator who ticked "None of these apply" on a
    multiselect with ``nothing_option`` (schemas/nothing_option.py) and no
    label gathers as ``[]``, an answer, so two who both found nothing agree.

    The value of a categorical answer is the *label name* whose stored value is
    truthy: radio stores ``{"positive": True}`` and likert ``{"2": "2"}``, so in
    both the name carries the answer.

    Historically this looked the schema up by name in the flat ``{Label: value}``
    container. A string never hashes to a ``Label``, so the lookup always missed
    and every metric in this module reported NaN over zero items for every
    schema of every kind. Fixed here; pinned by
    ``tests/unit/test_iaa_dispatcher_gathering.py``.

    ``scheme`` is what lets a *packed* type opt out of that convention entirely
    -- see `packed_answer`. Without it a hierarchical taxonomy gathered as the
    literal string "selected_labels" for every annotator.

    Items only one annotator answered are dropped. Every other gatherer here
    already filters at two, and keeping them made `n_items` count rows no
    measure could score: a scheme one person answered on three items reported
    three items and zero annotators, which reads as data loss rather than as
    "not enough people yet".
    """
    from potato.server_utils import annotation_values

    rows: Dict[str, Dict[str, Any]] = {}
    for iid in instance_ids:
        per_user: Dict[str, Any] = {}
        for uid, ustate in user_states.items():
            values = _schema_values(ustate, iid, schema_name, scheme)
            if not values:
                if nothing_as_empty and schema_name in _nothing_schemes(ustate, iid):
                    per_user[uid] = []
                continue
            packed = packed_answer(scheme, values) if scheme else None
            if packed is not None:
                names = packed
            else:
                names = annotation_values.selected_labels(values)
                if numeric and isinstance(values, dict):
                    # A slider or number answer of 0 is an answer, but
                    # selected_labels reads "0" as "not chosen" and the
                    # annotator vanished from the item.
                    names = list(names) + [
                        k for k, v in values.items()
                        if k not in names and _is_zero(v)
                        and _as_number(k, None) is None]
            if not names:
                if nothing_as_empty and schema_name in _nothing_schemes(ustate, iid):
                    per_user[uid] = []
                continue
            if numeric:
                if packed is not None:
                    vals = []
                    for atom in names:
                        try:
                            vals.append(float(atom))
                        except (TypeError, ValueError):
                            continue
                else:
                    vals = [v for v in (_as_number(n, values) for n in names)
                            if v is not None]
                if not vals:
                    continue
            else:
                vals = names
            per_user[uid] = vals
        if len(per_user) >= 2:
            rows[iid] = per_user
    return rows


#: Types whose stored dict is ``{one_fixed_key: the_whole_answer}`` -- the exact
#: inversion of the radio/likert convention `selected_labels` encodes, where the
#: *key* is the answer. Six of the seven set- and order-valued types are built
#: this way, and reading them through `selected_labels` returned the key name for
#: every annotator on every item: three annotators who picked three different
#: taxonomies all gathered as ``{"selected_labels"}``, so mean_jaccard was 1.0
#: and a taxonomy study reported perfect agreement whatever anyone selected.
#:
#: The unpacker returns the comparable atoms. Order matters for RANKING and is
#: ignored by MULTILABEL, so one list serves both.
def _unpack_joined(values: Dict[str, Any], key: str) -> List[str]:
    """``{"rank_order": "Cost,Agreement"}`` -> ``["Cost", "Agreement"]``."""
    raw = values.get(key)
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        return [str(v).strip() for v in raw if str(v).strip()]
    return [part.strip() for part in str(raw).split(",") if part.strip()]


def rank_tiers(order: Any) -> List[List[str]]:
    """``"B,D=A,C"`` -> ``[["B"], ["D", "A"], ["C"]]``: a ranking, best first,
    with the items it ties (joined by ``=``, the ranking schema's tie format)
    in one tier. Takes the stored string, or a list of tiers or tier strings."""
    if order is None:
        return []
    parts = order if isinstance(order, (list, tuple)) else str(order).split(",")
    tiers = []
    for part in parts:
        members = part if isinstance(part, (list, tuple)) else str(part).split("=")
        tier = [str(m).strip() for m in members if str(m).strip()]
        if tier:
            tiers.append(tier)
    return tiers


def _unpack_ranking(values: Dict[str, Any], key: str) -> List[str]:
    """``{"rank_order": "B,D=A,C"}`` -> ``["B", "A=D", "C"]``: one atom per
    tier, best first. Split on "," alone, a tie read as an item named "D=A".
    A tie stays one atom, its members sorted so that two annotators' ties
    compare equal; rank_tiers() splits it."""
    return ["=".join(sorted(tier)) for tier in rank_tiers(values.get(key))]


def _unpack_card_sort(values: Dict[str, Any], key: str) -> List[str]:
    """A card sort compares as the set of (group, card) placements.

    The blob is ``{"Group A": ["card1", "card2"], ...}``, and "did two people
    sort the cards the same way" is Jaccard over the placements, not over the
    group names -- every annotator sees the same groups, so a set of group names
    would agree perfectly by construction.
    """
    raw = values.get(key)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            return []
    if not isinstance(raw, dict):
        return []
    placements = []
    for group, cards in raw.items():
        if not isinstance(cards, (list, tuple)):
            continue
        for card in cards:
            placements.append(f"{group}\u241f{card}")
    return placements


def _unpack_single(values: Dict[str, Any], key: str) -> List[str]:
    """``{"selection": "A"}`` -> ``["A"]``. The answer is the value."""
    raw = values.get(key)
    if raw is None or str(raw) == "":
        return []
    return [str(raw)]


def _unpack_triage(values: Dict[str, Any], key: str) -> List[str]:
    """``{"decision": "accept"}`` -> ``["accept"]``. ``skip`` is the annotator
    saying they are unsure, not an answer, so it counts as none."""
    atoms = _unpack_single(values, key)
    return [] if atoms == ["skip"] else atoms


#: annotation_type -> (stored key, unpacker). The key is the widget's
#: ``label_name``, which is what becomes the dict key in the stored state.
_PACKED_ANSWER: Dict[str, Any] = {
    "hierarchical_multiselect": ("selected_labels", _unpack_joined),
    "ranking": ("rank_order", _unpack_ranking),
    "card_sort": (None, _unpack_card_sort),   # key is the schema's own name
    "conjoint": (None, _unpack_single),       # key is the schema's own name
    "pairwise": ("selection", _unpack_single),
    "triage": ("decision", _unpack_triage),
}


def packed_answer(scheme: Dict[str, Any], values: Any) -> Optional[List[str]]:
    """The comparable atoms for a packed type, or None if it is not one.

    ``None`` and ``[]`` mean different things: not-packed versus packed-and-empty.
    """
    atype = (scheme.get("annotation_type") or "").strip().lower()
    spec = _PACKED_ANSWER.get(atype)
    if spec is None:
        return None
    if atype == "pairwise" and _pairwise_mode(scheme) == "scale":
        spec = ("scale_value", _unpack_single)
    if not isinstance(values, dict):
        return []
    key, unpack = spec
    if key is None:
        key = str(scheme.get("name") or "")
    atoms = unpack(values, key)
    if atype == "ranking":
        atoms = expand_top_k(scheme, atoms)
    return atoms


def expand_top_k(scheme: Dict[str, Any], atoms: List[str]) -> List[str]:
    """A ``top_k`` ranking with its unranked labels as one tie at the bottom.

    A top-k answer stores only the ranked labels (``"C,A,F"``). Read as it is,
    the unranked labels drop out of every comparison, so two annotators who
    agree on what is *not* in their top 3 get no credit for it, and a label
    one ranked and the other left out is not compared at all. Placing the
    unranked labels level below the ranked ones (``"C,A,F,B=D=E=G"``) says
    what the annotator did: each ranked label is above each unranked one,
    and the unranked ones are not ordered among themselves. The tie machinery
    (Kendall tau-b, footrule over tiers) then scores it.

    Left as it is: a scheme without ``top_k``, an empty answer (no answer is
    not "everything unranked"), and an answer that names every label.
    """
    top_k = scheme.get("top_k")
    if not atoms or isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
        return atoms
    labels = [str(l.get("name") if isinstance(l, dict) else l)
              for l in scheme.get("labels") or []]
    ranked = {m for atom in atoms for m in str(atom).split("=") if m}
    rest = sorted(l for l in dict.fromkeys(labels) if l and l not in ranked)
    if not rest:
        return atoms
    return list(atoms) + ["=".join(rest)]


def _pairwise_mode(scheme: Dict[str, Any]) -> str:
    return str(scheme.get("mode") or "binary").strip().lower()


def _is_zero(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    try:
        return float(value) == 0.0
    except (TypeError, ValueError):
        return False


def _as_number(name: str, values: Any) -> Optional[float]:
    """
    Numeric reading of one selected option.

    Likert-style schemas put the number in the label *name* (``{"2": "2"}``);
    sliders and number inputs put it in the stored *value*. Try the name first,
    then the value, rather than assuming either.
    """
    try:
        return float(name)
    except (TypeError, ValueError):
        pass
    if isinstance(values, dict):
        try:
            return float(values.get(name))
        except (TypeError, ValueError):
            return None
    return None


def _gather_matrix(
    instance_ids: Iterable[str],
    user_states: Dict[str, Any],
    schema_name: str,
    scheme: Optional[Dict[str, Any]] = None,
):
    """
    Per item, ``{user_id: {sub_key: raw_value}}`` for a matrix-shaped schema.

    Deliberately not routed through ``selected_labels``: for these schemas the
    *key* names the sub-question and the *value* carries the answer, which is
    the exact inversion of the radio/likert convention that function encodes.
    Reading them the same way is what made multirate report zero annotators --
    ``_as_number`` was handed the row name "Urgency" and the label "Low" and
    could make a number of neither.
    """
    rows: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for iid in instance_ids:
        per_user: Dict[str, Dict[str, Any]] = {}
        for uid, ustate in user_states.items():
            values = _schema_values(ustate, iid, schema_name, scheme)
            if not isinstance(values, dict) or not values:
                continue
            if (scheme or {}).get("annotation_type") == "affect_grid":
                values = _affect_grid_axes(scheme, schema_name, values)
            answers = {str(k): v for k, v in values.items()
                       if v is not None and str(v) != ""}
            if answers:
                per_user[uid] = answers
        if len(per_user) >= 2:
            rows[iid] = per_user
    return rows


def _affect_grid_axes(scheme: Dict[str, Any], schema_name: str,
                      values: Dict[str, Any]) -> Dict[str, float]:
    """An affect_grid answer as ``{x_axis_name: x, y_axis_name: y}``.

    The point is stored as one JSON value under the scheme's own name. The
    continuous trace (``_data``) is not compared. Each axis becomes one
    interval sub-answer, so the report gives valence and arousal an alpha
    each; the pooled block treats the two axes as one scale.
    """
    from potato.server_utils.schemas.affect_grid import axis_names, parse_point

    raw = values.get(schema_name)
    if raw is None:
        others = [v for k, v in values.items() if k != "_data"]
        raw = others[0] if len(others) == 1 else None
    point = parse_point(raw)
    if point is None:
        return {}
    x_name, y_name = axis_names(scheme)
    return {x_name: point["x"], y_name: point["y"]}


#: Group keys `_aggregate_matrix` reserves for itself, so a sub-answer that
#: happens to be named `pooled` cannot overwrite the pooled block.
_MATRIX_RESERVED = frozenset({"pooled", "note"})


def _aggregate_matrix(rows, scheme: Dict[str, Any]):
    """
    Agreement for a scheme that holds several sub-answers at once.

    multirate asks N questions on one scale; constant_sum and soft_label
    distribute a quantity over N options. In all three the unit a reader cares
    about is the *sub-answer*, so this scores each one separately and then
    pools them, rather than collapsing the scheme to a single value.

    Both halves matter and neither substitutes for the other. The pooled number
    is the scheme's headline and is what a ten-row multirate would have got
    from ten separate likert schemes. The per-row numbers are why the compact
    widget is worth choosing: "they agree about urgency and not about tone" is
    the finding, and a pooled 0.4 hides it.

    The scale is decided from the stored values, not from the declared type: a
    multirate over ``[Low, Medium, High]`` is ordinal over label names, while
    constant_sum stores points. Ordering for the ordinal case comes from the
    scheme's own ``labels`` block, so "High" ranks above "Low" because the
    author said so rather than because of where it sorts alphabetically.
    """
    sub_keys: List[str] = []
    seen = set()
    # Declared order first, so the report reads down the widget.
    for declared in (scheme.get("options") or []):
        name = declared.get("name") if isinstance(declared, dict) else declared
        if isinstance(name, str) and name not in seen:
            seen.add(name)
            sub_keys.append(name)
    for _iid, per_user in rows.items():
        for _uid, answers in per_user.items():
            for key in answers:
                if key not in seen:
                    seen.add(key)
                    sub_keys.append(key)

    numeric = _matrix_is_numeric(rows)
    # bws and multi-dimension pairwise are matrix-shaped but their sub-answers
    # are item names and side picks -- categories with no order at all. Scoring
    # them as ordinal would rank "A" below "B" because of where they sort, and
    # report a weighted kappa that pretends a two-step disagreement exists.
    nominal_scale = (not numeric) and _matrix_is_nominal(scheme)
    ordering = None if (numeric or nominal_scale) else _scale_ordering(scheme)
    if numeric:
        aggregate = _aggregate_continuous
    elif nominal_scale:
        aggregate = _aggregate_nominal
    else:
        aggregate = (lambda g: _aggregate_ordinal(g, ordering))

    def _value(raw):
        if numeric:
            try:
                return float(raw)
            except (TypeError, ValueError):
                return None
        return str(raw)

    per_key_rows: Dict[str, Dict[str, Dict[str, list]]] = {}
    pooled_rows: Dict[str, Dict[str, list]] = {}
    for key in sub_keys:
        gathered: Dict[str, Dict[str, list]] = {}
        for iid, per_user in rows.items():
            answered = {}
            for uid, answers in per_user.items():
                if key not in answers:
                    continue
                value = _value(answers[key])
                if value is None:
                    continue
                answered[uid] = [value]
            if len(answered) >= 2:
                gathered[iid] = answered
                # The pooled unit is (item, sub-answer): two annotators rating
                # eight items on three rows agree or disagree 24 times, and
                # collapsing that to 8 would throw away two thirds of the
                # evidence the widget collected.
                pooled_rows[f"{iid}␟{key}"] = answered
        if gathered:
            per_key_rows[key] = gathered

    metrics: Dict[str, Any] = {}
    for key, gathered in per_key_rows.items():
        group = key if key not in _MATRIX_RESERVED else f"{key} (row)"
        metrics[group] = aggregate(gathered)

    metrics["pooled"] = aggregate(pooled_rows)

    annotators = set()
    for per_user in rows.values():
        annotators.update(per_user)
    metrics["n_rows"] = len(per_key_rows)
    metrics["n_items"] = len(rows)
    metrics["n_annotators"] = len(annotators)
    metrics["scale"] = ("interval" if numeric
                        else ("nominal" if nominal_scale else "ordinal"))
    if not per_key_rows:
        metrics["note"] = (
            "No sub-answer was given by two or more annotators on the same "
            "item, so there is nothing to compare.")
    return metrics


#: Matrix-shaped types whose sub-answers are unordered categories.
_NOMINAL_MATRIX_TYPES = frozenset({"bws", "best_worst_scaling", "pairwise"})


def _matrix_is_nominal(scheme: Dict[str, Any]) -> bool:
    atype = (scheme.get("annotation_type") or "").strip().lower()
    return atype in _NOMINAL_MATRIX_TYPES


def _matrix_is_numeric(rows) -> bool:
    """True when every stored sub-answer parses as a number."""
    saw_one = False
    for per_user in rows.values():
        for answers in per_user.values():
            for raw in answers.values():
                saw_one = True
                try:
                    float(raw)
                except (TypeError, ValueError):
                    return False
    return saw_one


def _scale_ordering(scheme: Dict[str, Any]) -> Optional[Dict[str, int]]:
    """``{label: rank}`` from the scheme's declared scale, or None.

    Without it the ordinal measures fall back to sorting the label names, and
    a scale of ``[Low, Medium, High]`` sorts to High < Low < Medium -- so a
    one-step disagreement is penalised as a two-step one and the coefficient
    is wrong rather than merely imprecise.
    """
    labels = scheme.get("labels")
    if not isinstance(labels, list) or len(labels) < 2:
        return None
    ordering = {}
    for rank, label in enumerate(labels):
        name = label.get("name") if isinstance(label, dict) else label
        if name is None:
            return None
        ordering[str(name)] = rank
    return ordering


def _gather_blobs(
    instance_ids: Iterable[str],
    user_states: Dict[str, Any],
    schema_name: str,
    scheme: Dict[str, Any],
):
    """
    Per item, return {user_id: [canonical objects]} for a ``_data``-blob schema.

    Image, audio, video and tiered annotation all serialize through the same
    ``annotation-data-input`` convention — one JSON string under a ``_data``
    label — so one gatherer covers every modality and
    ``annotation_values.comparable_value`` decides whether that blob becomes 2D
    shapes or timeline segments.
    """
    from potato.server_utils import annotation_values

    rows: Dict[str, Dict[str, Any]] = {}
    for iid in instance_ids:
        per_user: Dict[str, Any] = {}
        for uid, ustate in user_states.items():
            values = _schema_values(ustate, iid, schema_name)
            if values is None:
                # "Nothing to mark here" with no blob stored is the same
                # answer as an empty one (schemas/nothing_option.py).
                if schema_name in _nothing_schemes(ustate, iid):
                    per_user[uid] = []
                continue
            objects = annotation_values.comparable_value(scheme, values)
            if not isinstance(objects, list):
                continue
            # An empty list is a real answer ("nothing here"), so it is kept:
            # two annotators who both find nothing agree.
            per_user[uid] = objects
        if len(per_user) >= 2:
            rows[iid] = per_user
    return rows


def _nothing_schemes(ustate, iid) -> set:
    """The schemes this annotator answered "Nothing to mark here" on."""
    getter = getattr(ustate, "get_nothing_schemas", None)
    try:
        return set(getter(iid)) if callable(getter) else set()
    except Exception:
        return set()


def _gather_raw(
    instance_ids: Iterable[str],
    user_states: Dict[str, Any],
    schema_name: str,
):
    """
    Per item, ``{user_id: stored_value}`` with no interpretation at all.

    For schemas whose blob holds several independent layers, where deciding
    what "the value" is belongs to the measure rather than to the gatherer.
    """
    rows: Dict[str, Dict[str, Any]] = {}
    for iid in instance_ids:
        per_user = {}
        for uid, ustate in user_states.items():
            values = _schema_values(ustate, iid, schema_name)
            if values is None:
                continue
            per_user[uid] = values
        if len(per_user) >= 2:
            rows[iid] = per_user
    return rows


def _gather_spans(
    instance_ids: Iterable[str],
    user_states: Dict[str, Any],
    schema_name: str,
):
    """
    {item: {annotator: [spans]}}, where an annotator who saved the item and
    marked nothing counts with ``[]``.

    Empty answers used to be dropped, so "A found an entity, B found none"
    left the item with one annotator and it was never scored: every span
    measure read 1.0 for a study whose second annotator missed two of three
    entities. Items nobody marked anything on are still left out -- there is
    nothing to agree about.

    ``get_span_annotations`` returns a flat ``{SpanAnnotation: value}`` for
    every scheme on the item, not spans grouped by scheme. Reading it as
    ``{scheme: [spans]}`` found nothing, so every span measure at /admin/iaa
    was n/a with 0 items.
    """
    rows: Dict[str, Dict[str, list]] = {}
    for iid in instance_ids:
        per_user = {}
        for uid, ustate in user_states.items():
            spans = _spans_for_schema(ustate.get_span_annotations(iid), schema_name)
            if spans:
                per_user[uid] = list(spans)
            elif _saved_item(ustate, iid):
                per_user[uid] = []
        if any(per_user.values()):
            rows[iid] = per_user
    return rows


def _spans_for_schema(span_to_value, schema_name: str) -> list:
    """One scheme's spans from a user's flat ``{span: value}`` for an item."""
    out = []
    for span_obj in (span_to_value or {}):
        schema = (span_obj.get("schema") if isinstance(span_obj, dict)
                  else getattr(span_obj, "schema", None))
        if schema == schema_name:
            out.append(span_obj)
    return out


def _saved_item(ustate, iid) -> bool:
    """Whether this annotator saved anything on the item."""
    has_annotated = getattr(ustate, "has_annotated", None)
    try:
        return bool(has_annotated(iid)) if callable(has_annotated) else False
    except Exception:
        return False


def _text_length_for_item(item) -> int:
    """Best-effort character length of the item text used for span IAA."""
    if item is None:
        return 0
    try:
        text = item.get_text()
    except Exception:
        return 0
    return len(text) if isinstance(text, str) else 0


# ---------------------------------------------------------------------------
# Metric computation per kind
# ---------------------------------------------------------------------------

def _aggregate_nominal(rows):
    long_rows = []
    fleiss_inputs = []
    rated_items = []
    users_seen = set()
    for iid, per_user in rows.items():
        # Collapse multi-value into the first chosen label (single-label schema)
        flat = {u: v[0] for u, v in per_user.items() if v}
        if len(flat) < 2:
            continue
        users_seen.update(flat)
        rated_items.append(flat)
        for u, val in flat.items():
            long_rows.append((u, iid, val))
        fleiss_inputs.append(dict(Counter_(flat.values())))

    pair_users = sorted(users_seen)
    aligned_iids = [
        iid for iid, per_user in rows.items()
        if all(per_user.get(u) for u in pair_users)
    ]

    # Cohen's kappa is scored per pair on that pair's own overlap. Aligning
    # everyone first kept only the items EVERY annotator rated, which under
    # heterogeneous coverage is often none, and the coefficient was NaN.
    # `pairwise_cohen_kappa` is kept as an alias for scripts that read it.
    kappa = nominal.mean_cohen_kappa_over_shared_items(rated_items)
    result = {
        "alpha_nominal": alpha.krippendorff_alpha(long_rows, level="nominal"),
        "fleiss_kappa": nominal.fleiss_kappa(fleiss_inputs),
        "percent_agreement": nominal.mean_pairwise_agreement(rated_items),
        "cohen_kappa": kappa,
        "pairwise_cohen_kappa": kappa,
        "n_items": len(rows),
        "n_aligned_items": len(aligned_iids),
        "n_annotators": len(pair_users),
    }
    if rated_items and len({v for _u, _i, v in long_rows}) < 2:
        # "note" is the key the admin page prints beside the table.
        result["note"] = (
            "every annotator gave the same label on every item, so chance "
            "agreement is 1 and kappa and alpha are undefined. Perfect "
            "agreement, not a failed computation; percent_agreement shows it.")
    return result


def _aggregate_ordinal(rows, ordering: Optional[Dict[str, int]] = None):
    """
    Ordinal agreement, with the scale's own order when the scheme declares one.

    ``ordering`` maps label name -> position, from the scheme's ``labels``
    block. Without it every measure here falls back to sorting the label
    names, and ``alpha_ordinal`` degrades further still: Krippendorff's
    ordinal distance is ``abs(float(a) - float(b))``, which cannot parse
    "Serious" and drops to the *nominal* 0-or-1 distance -- so a labelled
    scale's "ordinal" alpha was its nominal alpha under another name, giving
    a one-step disagreement and a four-step one the same penalty.

    Mapping the labels to their declared ranks here fixes all four measures at
    once, because everything downstream then sees numbers.
    """
    long_rows = []
    seqs_by_user: Dict[str, dict] = defaultdict(dict)
    aligned_users = None
    for iid, per_user in rows.items():
        flat = {u: v[0] for u, v in per_user.items() if v}
        if ordering:
            flat = {u: ordering.get(str(val), val) for u, val in flat.items()}
        if len(flat) < 2:
            continue
        for u, val in flat.items():
            long_rows.append((u, iid, val))
        if aligned_users is None:
            aligned_users = set(flat)
        else:
            aligned_users &= set(flat)
        for u, val in flat.items():
            seqs_by_user[u][iid] = val
    weighted_lin = _pairwise_mean(seqs_by_user, ordinal.weighted_kappa, weights="linear")
    weighted_quad = _pairwise_mean(seqs_by_user, ordinal.weighted_kappa, weights="quadratic")
    rho = _pairwise_mean(seqs_by_user, ordinal.spearman_rho)
    return {
        "weighted_kappa_linear": weighted_lin,
        "weighted_kappa_quadratic": weighted_quad,
        "spearman_rho": rho,
        "alpha_ordinal": alpha.krippendorff_alpha(long_rows, level="ordinal"),
        "n_items": len(rows),
        "n_annotators": len(seqs_by_user),
    }


def _aggregate_continuous(rows):
    long_rows = []
    seqs_by_user: Dict[str, dict] = defaultdict(dict)
    for iid, per_user in rows.items():
        flat = {}
        for u, v in per_user.items():
            try:
                flat[u] = float(v[0])
            except (TypeError, ValueError):
                continue
        if len(flat) < 2:
            continue
        for u, val in flat.items():
            long_rows.append((u, iid, val))
            seqs_by_user[u][iid] = val

    pearson = _pairwise_mean(seqs_by_user, continuous.pearson_r)
    mae_val = _pairwise_mean(seqs_by_user, continuous.mae)
    rmse_val = _pairwise_mean(seqs_by_user, continuous.rmse)

    # ICC needs an items x raters matrix where every rater rates every item.
    users = sorted(seqs_by_user)
    aligned_iids = []
    matrix = []
    for iid, per_user in rows.items():
        try:
            row = [float(per_user[u][0]) for u in users]
        except (KeyError, TypeError, ValueError):
            continue
        matrix.append(row)
        aligned_iids.append(iid)
    icc_k = continuous.icc_2_k(matrix) if matrix and users else float("nan")

    return {
        "pearson_r": pearson,
        "mae": mae_val,
        "rmse": rmse_val,
        "alpha_interval": alpha.krippendorff_alpha(long_rows, level="interval"),
        "icc_2_k": icc_k,
        "n_items": len(rows),
        "n_aligned_items": len(aligned_iids),
        "n_annotators": len(users),
    }


def _aggregate_multilabel(rows):
    long_rows = []
    # Keyed by item, not appended to a list: a user who skipped an item gets a
    # shorter list, and positional pairing then compares two different items
    # from that point on.
    label_sets_by_user: Dict[str, dict] = defaultdict(dict)
    for iid, per_user in rows.items():
        # [] is a "None of these apply" answer (_gather_labels); a skipped
        # item is not gathered at all.
        flat = {u: frozenset(v) for u, v in per_user.items() if v is not None}
        if len(flat) < 2:
            continue
        for u, val in flat.items():
            long_rows.append((u, iid, val))
            label_sets_by_user[u][iid] = val
    return {
        "mean_jaccard": multilabel.mean_jaccard(label_sets_by_user),
        "alpha_masi": multilabel.alpha_masi(long_rows),
        "n_items": len(rows),
        "n_annotators": len(label_sets_by_user),
    }


def _aggregate_ranking(rows):
    seqs_by_user: Dict[str, dict] = defaultdict(dict)
    for iid, per_user in rows.items():
        flat = {u: list(v) for u, v in per_user.items() if v}
        if len(flat) < 2:
            continue
        for u, val in flat.items():
            seqs_by_user[u][iid] = val
    tau = _pairwise_rank_mean(seqs_by_user, ranking.kendall_tau)
    footrule = _pairwise_rank_mean(seqs_by_user, ranking.spearman_footrule)
    return {
        "kendall_tau": tau,
        "spearman_footrule": footrule,
        "n_items": len(rows),
        "n_annotators": len(seqs_by_user),
    }


def _aggregate_blobs(rows, scheme: Dict[str, Any], match_threshold: float = 0.5):
    """
    Agreement over 2D shapes or timeline segments.

    Four numbers, because annotators disagree in distinguishable ways and one
    scalar would hide which:

    ``mean_agreement``          overall, penalizing both bad boundaries and
                                missed objects (the measure adjudication routes on)
    ``mean_matched_iou``        boundary quality *given* both annotators found
                                the object — high here with low detection_f1
                                means they draw well but miss things
    ``detection_f1``            did they find the same objects at all
    ``mean_object_count_diff``  the crudest signal, and often the first to move

    Deliberately **not** Krippendorff's alpha over IoU. Because IoU distance is
    bounded in [0, 1], randomly paired shapes saturate at distance ~1, expected
    disagreement collapses to ~1, and alpha degenerates to ``1 - mean distance``
    with no working chance correction. Braylan, Alonso & Lease (WWW 2022,
    arXiv:2212.09503) measured the consequence on exactly these tasks: alpha
    ranks L2 (0.687) above IoU (0.505) and GIoU (0.507) for bounding boxes,
    inverting the ordering their distribution-based measures and practitioners
    both give. Chance-corrected detection/classification alpha and the
    sigma/KS measures are tracked separately.
    """
    from potato.server_utils import annotation_values
    from potato.server_utils.iaa import geometry

    temporal = annotation_values.supports_temporal(scheme)
    sim_fn = geometry.temporal_similarity if temporal else None

    agreements: List[float] = []
    matched_ious: List[float] = []
    detection_f1s: List[float] = []
    count_diffs: List[float] = []
    annotators = set()
    n_items = 0
    n_empty_pairs = 0
    n_scored_pairs = 0

    for iid, per_user in rows.items():
        users = sorted(per_user)
        if len(users) < 2:
            continue
        annotators.update(users)
        n_items += 1
        for i in range(len(users)):
            for j in range(i + 1, len(users)):
                a = per_user[users[i]]
                b = per_user[users[j]]

                if not a and not b:
                    # Both marked nothing. This is not evidence of agreement:
                    # scored as a perfect pair it gave a study where nobody drew
                    # anything detection_f1 1.0 and mean_agreement 1.0 over
                    # every item, which is exactly what a well-executed task
                    # looks like. It is also the conventional treatment --
                    # COCO-style AP contributes nothing for an image with no
                    # ground truth and no predictions. Counted, not scored, so
                    # the reader can still see how much of the task was blank.
                    n_empty_pairs += 1
                    continue

                n_scored_pairs += 1

                d = annotation_values.distance(scheme, a, b, match_threshold)
                if d is not None:
                    agreements.append(1.0 - d)

                count_diffs.append(abs(len(a) - len(b)))

                if not a or not b:
                    # One annotator marked nothing: a total detection miss.
                    detection_f1s.append(0.0)
                    continue

                matches, _un_a, _un_b = geometry.match_instances(
                    a, b, match_threshold, sim_fn=sim_fn)
                detection_f1s.append(2.0 * len(matches) / (len(a) + len(b)))
                matched_ious.extend(score for _i, _j, score in matches)

    def _mean(xs):
        return sum(xs) / len(xs) if xs else float("nan")

    result = {
        "mean_agreement": _mean(agreements),
        "mean_matched_iou": _mean(matched_ious),
        "detection_f1": _mean(detection_f1s),
        "mean_object_count_diff": _mean(count_diffs),
        "n_items": n_items,
        "n_annotators": len(annotators),
        "n_scored_pairs": n_scored_pairs,
        "n_empty_pairs": n_empty_pairs,
    }
    if not n_scored_pairs:
        result["note"] = (
            f"Neither annotator marked anything on any of the {n_items} "
            f"overlap item(s), so there is nothing to compare. An empty answer "
            f"matching another empty answer is not agreement.")

    # The chance-corrected measures this docstring promised. Spatial only:
    # the sigma baseline is built from between-ITEM distances, and for temporal
    # segments "a segment from another clip" is not a meaningful comparison
    # when clips differ in length.
    if not temporal and n_items:
        try:
            from potato.server_utils.iaa import geometry_agreement as ga

            report = ga.geometry_agreement(rows, threshold=match_threshold)
            result["sigma"] = report["localization"]["sigma"]
            result["ks"] = report["localization"]["ks"]
            result["detection_alpha"] = report["detection"]["alpha"]
            result["classification_alpha"] = report["classification"]["alpha"]
            # Carry the reasons through: a bare NaN in an admin table cannot
            # be told apart from a broken computation.
            for source, key in (("detection", "detection_alpha_note"),
                                ("classification", "classification_alpha_note")):
                note = report[source].get("undefined_because")
                if note:
                    result[key] = note
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("geometry agreement failed: %s", exc)

    # Agreement over each declared per-object attribute (occlusion, ...),
    # computed over the same matched objects.
    if not temporal and n_items and scheme.get("attributes"):
        try:
            from potato.server_utils.iaa.attribute_agreement import attribute_agreement
            from potato.server_utils.schemas.object_attributes import normalize_attributes

            labels = [l if isinstance(l, str) else (l or {}).get("name")
                      for l in scheme.get("labels") or []]
            definitions = normalize_attributes(
                scheme["attributes"], [str(n) for n in labels], scheme.get("name", ""),
                shape_refs=scheme.get("annotation_type") == "image_annotation")
            result["attributes"] = attribute_agreement(rows, definitions, match_threshold)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("attribute agreement failed: %s", exc)

    return result


def _object_attribute_report(scheme, raw_rows):
    """Attribute agreement for a spatial or video scheme from raw stored values."""
    from potato.server_utils.iaa import attribute_agreement as aa
    from potato.server_utils.schemas.object_attributes import normalize_attributes

    labels = [l if isinstance(l, str) else (l or {}).get("name")
              for l in scheme.get("labels") or []]
    definitions = normalize_attributes(
        scheme["attributes"], [str(n) for n in labels], scheme.get("name", ""), keyframes=True)
    if scheme.get("annotation_type") == "spatial_annotation":
        from potato.server_utils.iaa.structured import SPATIAL_MATCH
        rows = {iid: {uid: aa.spatial_tracks_with_attributes(v) for uid, v in per_user.items()}
                for iid, per_user in raw_rows.items()}
        return aa.attribute_agreement(rows, definitions, SPATIAL_MATCH,
                                      to_canonical=aa.spatial_track_canonical,
                                      similarity=aa.spatial_track_similarity,
                                      attribute_steps=aa.spatial_track_steps)
    rows = {iid: {uid: aa.track_objects(v) for uid, v in per_user.items()}
            for iid, per_user in raw_rows.items()}
    report = aa.attribute_agreement(rows, definitions, 0.5, to_canonical=aa.track_canonical,
                                    similarity=aa.track_similarity,
                                    attribute_steps=aa.video_track_steps)
    # Tracks with no normalized box cannot be matched (track_similarity), so
    # they are counted where the reader sees the alpha they are missing from.
    # Point tracks have no box by design and are scored under "points".
    from potato.server_utils.video_points import is_point_keyframe
    unboxed = sum(1 for per_user in rows.values() for tracks in per_user.values()
                  for track in tracks if not aa.has_normalized_box(track)
                  and not ((track.get("keyframes") or {}) and all(
                      is_point_keyframe(kf) for kf in track["keyframes"].values())))
    if unboxed:
        for entry in report.values():
            entry["n_tracks_without_normalized_boxes"] = unboxed
    return report


def _parse_caption_rows(rows):
    """
    ``{item: {annotator: [{"region", "caption"}]}}`` from the stored blobs.

    Parsed here rather than in the measure because the measure is also called
    directly with already-parsed data by tests and by analysis scripts, and a
    function that accepted both shapes would have to guess which it got.
    """
    import json as _json

    parsed = {}
    for item_id, per_user in rows.items():
        entries = {}
        for user_id, stored in per_user.items():
            value = stored
            if isinstance(value, dict):
                value = next(iter(value.values()), None)
            if isinstance(value, str):
                try:
                    value = _json.loads(value)
                except ValueError:
                    continue
            if isinstance(value, dict):
                captions = value.get("captions")
                if isinstance(captions, list):
                    entries[user_id] = captions
        if len(entries) >= 2:
            parsed[item_id] = entries
    return parsed


def _aggregate_span(span_rows, find_item):
    """``find_item`` is a ``id -> Item or None`` callable, not a mapping: the
    span length has to come from the item, and a mapping would have to be
    materialized first — see potato/item_store.py."""
    token_kappas = []
    f1_exact = []
    f1_partial = []
    alphas_u = []
    gammas = []
    n_items = 0
    annotators = set()
    for iid, per_user in span_rows.items():
        if len(per_user) < 2:
            continue
        item = find_item(iid)
        length = _text_length_for_item(item)
        if length <= 0:
            continue
        annotators.update(per_user)
        n_items += 1
        try:
            tk = span.token_level_kappa(per_user, length)
            if tk == tk:
                token_kappas.append(tk)
        except Exception as exc:
            logger.debug("token_level_kappa failed on %s: %s", iid, exc)
        try:
            exact = span.pairwise_span_f1(per_user, partial=False)
            partial = span.pairwise_span_f1(per_user, partial=True)
            if exact == exact:
                f1_exact.append(exact)
            if partial == partial:
                f1_partial.append(partial)
        except Exception as exc:
            logger.debug("span_f1 failed on %s: %s", iid, exc)
        try:
            au = span.positional_alpha(per_user, length)
            if au == au:
                alphas_u.append(au)
        except Exception as exc:
            logger.debug("positional_alpha failed on %s: %s", iid, exc)
        try:
            g = span.gamma(per_user, length=length)
            if g == g:
                gammas.append(g)
        except Exception as exc:
            logger.debug("gamma failed on %s: %s", iid, exc)

    def _mean(xs):
        return sum(xs) / len(xs) if xs else float("nan")

    return {
        "token_level_kappa": _mean(token_kappas),
        "span_f1_exact": _mean(f1_exact),
        "span_f1_partial": _mean(f1_partial),
        "positional_alpha": _mean(alphas_u),
        "gamma_mathet": _mean(gammas),
        "n_items": n_items,
        "n_annotators": len(annotators),
    }


# ---------------------------------------------------------------------------
# Pairwise helpers
# ---------------------------------------------------------------------------

def _shared_items(seqs_by_user, a, b):
    """The item ids both annotators answered, sorted.

    ``seqs_by_user`` maps annotator -> {item_id: value}. Each annotator's
    values used to be one list, and a pair was scored on the first
    min(len) entries of each, which are different items as soon as coverage
    is uneven: two annotators who agreed on every shared item read MAE 0.8
    and linear kappa 0.5.
    """
    return sorted(set(seqs_by_user[a]) & set(seqs_by_user[b]), key=str)


def _pairwise_mean(seqs_by_user, fn, **kwargs):
    """Mean of ``fn`` over annotator pairs, each scored on its shared items."""
    users = sorted(seqs_by_user, key=str)
    out = []
    for i, ua in enumerate(users):
        for ub in users[i + 1:]:
            shared = _shared_items(seqs_by_user, ua, ub)
            if len(shared) < 2:
                continue
            a = [seqs_by_user[ua][iid] for iid in shared]
            b = [seqs_by_user[ub][iid] for iid in shared]
            try:
                v = fn(a, b, **kwargs)
                if v == v:
                    out.append(v)
            except Exception as exc:
                logger.debug("pairwise metric %s failed: %s", fn.__name__, exc)
    return sum(out) / len(out) if out else float("nan")


def _pairwise_rank_mean(seqs_by_user, fn):
    """Mean of ``fn`` over every (pair, shared item): two annotators'
    rankings of the same item."""
    users = sorted(seqs_by_user, key=str)
    out = []
    for i, ua in enumerate(users):
        for ub in users[i + 1:]:
            for iid in _shared_items(seqs_by_user, ua, ub):
                try:
                    v = fn(seqs_by_user[ua][iid], seqs_by_user[ub][iid])
                    if v == v:
                        out.append(v)
                except Exception:
                    continue
    return sum(out) / len(out) if out else float("nan")


# ---------------------------------------------------------------------------
# Top-level entry point
# ---------------------------------------------------------------------------

def compute_overlap_iaa(item_state_manager, user_state_manager, config: Dict[str, Any],
                        instance_ids: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """
    Compute IAA across the overlap-sample items that have reached their cap.

    Args:
        instance_ids: Restrict the report to these items. Used by
            :mod:`potato.server_utils.iaa.drift` to score one time window at a
            time -- the windowed report has to run the SAME metric per schema
            as the whole-project one, or a drop between two windows could be
            an artefact of two different measures rather than a real change.
            Items outside the set are excluded before the cap check, so a
            window keeps only the items that both fall in it and are
            saturated.

    Returns a dict shape:
        {
            "schemas": {
                "<schema_name>": {
                    "kind": "<SchemaKind value>",
                    "annotation_type": "<from config>",
                    "metrics": { <metric>: <float|null>, ... },
                    "n_items": int,
                    "n_annotators": int,
                }
            },
            "items": {
                "<instance_id>": {
                    "annotators": [...],
                    "cap": int,
                    "schemas": {
                        "<schema_name>": { ... per-item metric breakdown ... }
                    }
                }
            },
            "n_overlap_items": int,
            "n_items_below_cap": int,   # 2+ annotators, short of the cap
            "n_items_uncapped": int,    # 2+ annotators, no cap set
        }
    """
    schemes = _extract_schemes(config)
    if not schemes:
        return {"schemas": {}, "items": {}, "n_overlap_items": 0,
                "n_items_below_cap": 0, "n_items_uncapped": 0}

    # Overlap items: per-item cap >= 2 AND saturated.
    wanted = set(instance_ids) if instance_ids is not None else None
    overlap_items = []
    # Items with two or more annotators that have not yet reached their cap.
    # Counted rather than scored, because a partly-annotated item's agreement
    # moves as the remaining annotators arrive. Reported so that "not yet" is
    # distinguishable from "nothing": without it a study whose items are each
    # one annotator short reports zero overlap items and null coefficients,
    # which is byte-for-byte what a study nobody has touched reports.
    n_items_below_cap = 0
    # Items with two or more annotators and no cap at all (the default: no
    # num_annotators_per_item). They never reach a cap, so they are never
    # scored; counted so the page can say why it shows nothing, where it
    # used to report zero overlap items and null coefficients unexplained.
    n_items_uncapped = 0
    for iid, item in item_state_manager.iter_items():
        if wanted is not None and iid not in wanted:
            continue
        cap = item_state_manager._get_annotator_cap_for_item(iid)
        if cap is None or cap < 2:
            if (cap is None or cap <= 0) and \
                    len(item_state_manager.instance_annotators[iid]) >= 2:
                n_items_uncapped += 1
            continue
        if len(item_state_manager.instance_annotators[iid]) < cap:
            if len(item_state_manager.instance_annotators[iid]) >= 2:
                n_items_below_cap += 1
            continue
        overlap_items.append(iid)

    # Build {user_id: user_state} for users who touched any overlap item.
    relevant_user_ids = set()
    for iid in overlap_items:
        relevant_user_ids.update(item_state_manager.instance_annotators[iid])
    user_states = {}
    for uid in relevant_user_ids:
        ustate = user_state_manager.get_user_state(uid) if hasattr(user_state_manager, "get_user_state") else None
        if ustate is not None:
            user_states[uid] = ustate

    from potato.annotator_origin import (
        has_machine_participants, partition, summarize,
    )

    # Rater kind decides which raters a coefficient is computed over, and the
    # split happens here rather than inside the gatherers. Every gatherer takes
    # the same {user_id: user_state} mapping and every aggregator derives
    # n_annotators from the rows it was handed, so restricting this one dict and
    # re-running the same per-schema pipeline yields a correct report per
    # partition with no gatherer or aggregator knowing that origin exists.
    groups = partition(user_states)

    def _report_for(states: Dict[str, Any]) -> Dict[str, Any]:
        schemas, items = _schema_reports(
            overlap_items, states, schemes, item_state_manager)
        return {"schemas": schemas, "items": items}

    human = _report_for(groups["human"])

    if not has_machine_participants(user_states):
        # No machine raters, so there is nothing to separate and the report is
        # byte-identical to the one this function produced before partitioning
        # existed. Every study that does not declare a machine annotator keeps
        # exactly the numbers it had.
        return {
            "schemas": human["schemas"],
            "items": human["items"],
            "n_overlap_items": len(overlap_items),
            "n_items_below_cap": n_items_below_cap,
            "n_items_uncapped": n_items_uncapped,
        }

    machine = _report_for(groups["machine"])
    pooled = _report_for(user_states)

    # The headline stays human-only once any machine rater is present. Leaving
    # it pooled is the bug: a reader takes the top-level number for inter-human
    # reliability, and a run of the LLM simulator against a live study would
    # quietly move it. The pooled figure is still reported, under a name that
    # says what it mixes.
    return {
        "schemas": human["schemas"],
        "items": human["items"],
        "n_overlap_items": len(overlap_items),
        "n_items_below_cap": n_items_below_cap,
        "n_items_uncapped": n_items_uncapped,
        "partitions": {
            "human_human": human,
            "machine_machine": machine,
            "pooled": pooled,
        },
        "annotators": summarize(user_states),
        "pooling": {
            "headline": "human_human",
            "note": (
                "Machine raters are declared in this study, so the headline "
                "figures cover human annotators only. Tool-versus-tool "
                "agreement is under partitions.machine_machine, and the mixed "
                "figure under partitions.pooled -- a coefficient over a "
                "mixed human/machine reliability matrix is not an estimate of "
                "either group's reliability."
            ),
        },
    }


def _schema_reports(overlap_items, user_states, schemes, item_state_manager):
    """Per-schema metrics and the per-item breakdown, for one set of raters.

    Split out of ``compute_overlap_iaa`` so the same pipeline can run once per
    rater partition. ``item_report`` is built fresh per call rather than shared:
    the loop writes each schema's per-item annotator count into it, so one
    shared dict would have each partition overwrite the last one's counts.
    """
    schema_report: Dict[str, Any] = {}
    item_report: Dict[str, Any] = {iid: {
        "annotators": sorted(item_state_manager.instance_annotators[iid]),
        "cap": item_state_manager._get_annotator_cap_for_item(iid),
        "schemas": {},
    } for iid in overlap_items}

    for scheme in schemes:
        name = scheme.get("name")
        if not name:
            continue
        kind = classify_schema(scheme)
        if kind in (SchemaKind.TEXT, SchemaKind.UNSUPPORTED):
            continue
        if kind == SchemaKind.SPAN:
            rows = _gather_spans(overlap_items, user_states, name)
            metrics = _aggregate_span(rows, item_state_manager.find_item)
            # Per-span attributes (a claim's stance), over the spans two or
            # more annotators marked in the same place.
            if scheme.get("attributes"):
                try:
                    from potato.server_utils.iaa import attribute_agreement as aa
                    metrics["attributes"] = aa.span_attribute_report(scheme, rows)
                except Exception as exc:  # pragma: no cover - defensive
                    logger.warning("span attribute agreement failed for %s: %s", name, exc)
        elif kind in (SchemaKind.RELATION, SchemaKind.COREFERENCE,
                      SchemaKind.EVENT):
            from potato.server_utils.iaa import links as link_iaa
            rows = link_iaa.gather_links(overlap_items, user_states, scheme,
                                         kind.value)
            metrics = link_iaa.link_report(rows, kind.value)
        elif kind == SchemaKind.EPISODE:
            from potato.server_utils.iaa import episodes as episode_iaa
            # The raw stored blob, not a pre-parsed one: the episode report
            # parses each layer itself so it cannot drift from what the
            # timeline wrote.
            rows = _gather_raw(overlap_items, user_states, name)
            metrics = episode_iaa.episode_report(rows, scheme)
        elif kind == SchemaKind.CAPTION:
            from potato.server_utils.iaa import captions as caption_iaa

            rows = _gather_raw(overlap_items, user_states, name)
            metrics = caption_iaa.region_caption_report(
                _parse_caption_rows(rows),
                distance=(scheme.get("agreement_distance") or "token"))
        elif kind == SchemaKind.GROUNDING:
            from potato.server_utils.iaa import grounding as grounding_iaa
            # Raw, like the episode and rollout reports: the blob holds three
            # independent layers and the measure that scores each one parses it,
            # so the report cannot drift from what the client wrote.
            rows = _gather_raw(overlap_items, user_states, name)
            metrics = grounding_iaa.grounding_report(rows, scheme)
        elif kind == SchemaKind.ROLLOUT:
            from potato.server_utils.iaa import rollouts as rollout_iaa
            # Raw for the same reason the episode report takes it raw: the four
            # layers are parsed by the measure that scores them, so the report
            # cannot drift from what the client wrote.
            rows = _gather_raw(overlap_items, user_states, name)
            metrics = rollout_iaa.rollout_report(rows, scheme)
        elif kind == SchemaKind.GLOSS:
            from potato.server_utils.iaa.glossing import gloss_report
            rows = _gather_raw(overlap_items, user_states, name)
            metrics = gloss_report(rows, scheme)
        elif kind == SchemaKind.VOLUME:
            from potato.server_utils.iaa.volume_agreement import volume_report
            rows = _gather_raw(overlap_items, user_states, name)
            metrics = volume_report(rows, scheme)
        elif kind == SchemaKind.GENE_MODEL:
            from potato.server_utils.iaa.gene_models import gene_model_report
            rows = _gather_raw(overlap_items, user_states, name)
            metrics = gene_model_report(rows)
        elif kind in (SchemaKind.SPATIAL, SchemaKind.SEGMENTS, SchemaKind.TRACE):
            from potato.server_utils.iaa import structured
            rows = _gather_raw(overlap_items, user_states, name)
            if kind == SchemaKind.SPATIAL:
                metrics = structured.spatial_report(rows)
            elif kind == SchemaKind.SEGMENTS:
                metrics = structured.segment_report(rows)
            else:
                metrics = structured.trace_report(rows, name)
        elif kind == SchemaKind.MATRIX:
            rows = _gather_matrix(overlap_items, user_states, name, scheme)
            metrics = _aggregate_matrix(rows, scheme)
        elif kind in (SchemaKind.GEOMETRY, SchemaKind.TEMPORAL):
            rows = _gather_blobs(overlap_items, user_states, name, scheme)
            metrics = _aggregate_blobs(rows, scheme)
        else:
            from potato.server_utils.schemas.nothing_option import offers_nothing_option
            rows = _gather_labels(overlap_items, user_states, name,
                                  numeric=(kind == SchemaKind.CONTINUOUS),
                                  scheme=scheme,
                                  nothing_as_empty=(kind == SchemaKind.MULTILABEL
                                                    and offers_nothing_option(scheme)))
            if kind == SchemaKind.NOMINAL:
                metrics = _aggregate_nominal(rows)
            elif kind == SchemaKind.ORDINAL:
                # The scheme's own label order, so a `labels: [Minor, Serious,
                # Critical]` scale is not ranked alphabetically.
                metrics = _aggregate_ordinal(rows, _scale_ordering(scheme))
            elif kind == SchemaKind.CONTINUOUS:
                metrics = _aggregate_continuous(rows)
            elif kind == SchemaKind.MULTILABEL:
                metrics = _aggregate_multilabel(rows)
            elif kind == SchemaKind.RANKING:
                metrics = _aggregate_ranking(rows)
            else:
                continue
        # Per-object attributes on point-cloud objects and video tracks. Image
        # shapes get theirs inside _aggregate_blobs, over the same matching.
        if scheme.get("attributes") and scheme.get("annotation_type") in (
                "spatial_annotation", "video_annotation") and isinstance(metrics, dict):
            try:
                metrics["attributes"] = _object_attribute_report(
                    scheme, _gather_raw(overlap_items, user_states, name))
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("attribute agreement failed for %s: %s", name, exc)
        # Video tracks: whether the annotators kept the same objects under the
        # same ids, which frame-level matching cannot see.
        if scheme.get("annotation_type") == "video_annotation" and isinstance(metrics, dict):
            from potato.server_utils.iaa.identity import video_identity
            try:
                tracks_identity = video_identity(_gather_raw(overlap_items, user_states, name))
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("identity agreement failed for %s: %s", name, exc)
                tracks_identity = None
            if tracks_identity is not None:
                metrics["identity"] = tracks_identity
            # Points on frames and point tracks: how far apart, not how much
            # overlap (a point has no area).
            from potato.server_utils.iaa.video_points import video_point_report
            try:
                points = video_point_report(_gather_raw(overlap_items, user_states, name), scheme)
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("point agreement failed for %s: %s", name, exc)
                points = None
            if points is not None:
                metrics["points"] = points
            # Relations between tracks (scene graphs), over tracks matched
            # across annotators.
            if scheme.get("relations"):
                from potato.server_utils.iaa.relations import relation_agreement
                try:
                    relations = relation_agreement(_gather_raw(overlap_items, user_states, name))
                except Exception as exc:  # pragma: no cover - defensive
                    logger.warning("relation agreement failed for %s: %s", name, exc)
                    relations = None
                if relations is not None:
                    metrics["relations"] = relations
        schema_report[name] = {
            "kind": kind.value,
            "annotation_type": scheme.get("annotation_type"),
            "metrics": metrics,
        }
        for iid in rows if kind != SchemaKind.SPAN else rows:
            item_report.setdefault(iid, {"annotators": [], "cap": -1, "schemas": {}})
            item_report[iid]["schemas"][name] = {"n_annotators": len(rows[iid])}

    return schema_report, item_report


def json_safe(value: Any) -> Any:
    """
    Replace NaN/Infinity with ``None`` so a report can be serialized as JSON.

    An undefined metric is legitimately NaN in Python, but ``NaN`` is **not
    valid JSON** (RFC 8259). Python's own ``json`` emits the bare token and its
    own loader accepts it, which hides the problem locally — but simplejson,
    Go, Rust and, critically, the browser's ``JSON.parse`` all reject it. So
    ``/admin/iaa`` produced a response strict clients could not read at all,
    and before the gathering fix every metric was NaN, meaning *every* response.

    ``null`` is also the more honest encoding: "this metric is not defined for
    this data", rather than a number that happens to compare false with itself.
    """
    if isinstance(value, dict):
        return {k: json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    if isinstance(value, float) and (value != value or value in (
            float("inf"), float("-inf"))):
        return None
    return value


def _extract_schemes(config: Dict[str, Any]):
    """Pull annotation_schemes from the config (top-level or under a phase)."""
    if "annotation_schemes" in config and isinstance(config["annotation_schemes"], list):
        return config["annotation_schemes"]
    schemes = []
    phases = config.get("phases", {}) or {}
    for key, val in phases.items():
        if isinstance(val, dict) and isinstance(val.get("annotation_schemes"), list):
            schemes.extend(val["annotation_schemes"])
    return schemes


# Local imports placed at the bottom to avoid circular imports at module load.
from collections import Counter as Counter_  # noqa: E402
