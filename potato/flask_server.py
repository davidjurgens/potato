"""
Flask Server Driver

The main Flask server implementation for the annotation platform.
Features include:
- User authentication and session management
- Annotation state tracking
- Multi-phase annotation workflow
- Survey flow support
- Data loading and persistence
- AI augmentation support
- Active learning integration
- Admin dashboard functionality

The server handles:
1. Data loading from various file formats (JSON, CSV, TSV, JSONL)
2. User session management and authentication
3. Annotation submission and validation
4. Phase progression and workflow management
5. AI hint generation and integration
6. Active learning model training and instance reordering
7. Admin dashboard data generation
8. Configuration management and validation

Key Components:
- Flask application setup and configuration
- Data loading and preprocessing
- User state initialization
- Annotation scheme processing
- Template rendering and customization
- Session timeout management
- Error handling and logging
"""
from __future__ import annotations
from dataclasses import dataclass

import logging
import os
import sys
import random
import json
import re
from collections import deque, defaultdict, Counter, OrderedDict
from itertools import zip_longest
import string
import threading
import yaml
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Any

from tqdm import tqdm

import flask
from flask import Flask, session, render_template, request, redirect, url_for, jsonify, make_response
from bs4 import BeautifulSoup
import shutil

from dataclasses import dataclass

# Get current working directory and program directory
cur_working_dir = os.getcwd() #get the current working dir
cur_program_dir = os.path.dirname(os.path.abspath(__file__)) #get the current program dir (for the case of pypi, it will be the path where potato is installed)
flask_templates_dir = os.path.join(cur_program_dir,'templates') #get the dir where the flask templates are saved
base_html_dir = os.path.join(cur_program_dir,'base_htmls') #get the dir where the the base_html templates files are saved

#insert the current program dir into sys path
sys.path.insert(0, cur_program_dir)

from potato.item_state_management import ItemStateManager, Item, Label, SpanAnnotation, TemplateItem
from potato.item_state_management import get_item_state_manager, init_item_state_manager
from potato.user_state_management import UserStateManager, UserState, TrainingState, get_user_state_manager, init_user_state_manager
from potato.authentication import UserAuthenticator
from potato.phase import UserPhase
from potato.expertise_manager import init_expertise_manager, get_expertise_manager, clear_expertise_manager
from potato.quality_control import (
    init_quality_control_manager, get_quality_control_manager,
    quality_control_needed,
    clear_quality_control_manager, count_dataset_items
)
from potato.adjudication import (
    init_adjudication_manager, get_adjudication_manager, clear_adjudication_manager
)
from potato.diversity_manager import (
    init_diversity_manager, get_diversity_manager, clear_diversity_manager
)
from potato.knowledge_base import init_kb_manager
from potato.plugins import plugin_assets

from potato.solo_mode import init_solo_mode_manager, get_solo_mode_manager
from potato.solo_mode.routes import solo_mode_bp

from potato.qda_mode import init_qda_mode_manager

from potato.server_utils.arg_utils import arguments
from potato.server_utils.config_module import init_config, config
from potato.server_utils.prolific_apis import ProlificStudy
from potato.server_utils.mturk_apis import init_mturk_hit, get_mturk_hit
from potato.server_utils.json import easy_json
from potato.server_utils.instance_display import InstanceDisplayRenderer, get_instance_display_renderer
from potato.server_utils.transcripts.binding import enrich_record as enrich_transcript_record

# This allows us to create an AI endpoint for the system to interact with as needed (if configured)
from potato.ai.ai_endpoint import get_ai_endpoint

# AI support initialization
from potato.ai.ai_prompt import init_ai_prompt
from potato.ai.ai_cache import init_ai_cache_manager, get_ai_cache_manager
from potato.ai.ai_help_wrapper import init_dynamic_ai_help

# Initialize Flask app
app = Flask(__name__)
app.register_blueprint(solo_mode_bp)
from potato.judge_calibration.routes import judge_calibration_bp
app.register_blueprint(judge_calibration_bp)
from potato.labeling_engine.api.routes import engine_bp
app.register_blueprint(engine_bp)
# Note: qda_mode_bp is registered on the *served* app in
# potato.routes.configure_routes (the module-level `app` here is discarded
# and rebuilt by create_app), so it is intentionally not registered here.

# Web agent recording and proxy blueprints (registered lazily in configure_app
# only when web_agent display types are configured)

# Secret key will be set in configure_app() from config

# Use centralized logging configuration
from potato.logging_config import get_logger, setup_logging
logger = get_logger(__name__)

_FRONTEND_TEMPLATE_TEXT_CACHE: dict[str, tuple[float, str]] = {}

# Set random seed for reproducible behavior
random.seed(0)

# Global variables for file management and user tracking
domain_file_path = ""
file_list = []
file_list_size = 0
default_port = 8000
user_dict = {}

file_to_read_from = ""

# User story position tracking and response queue management
user_story_pos = defaultdict(lambda: 0, dict())
user_response_dicts_queue = defaultdict(deque)

# path to save user information
USER_CONFIG_PATH = "user_config.json"
DEFAULT_LABELS_PER_INSTANCE = 3

# Hacky nonsense - schema label to color mapping
schema_label_to_color = {}

# Global Prolific study instance for API integration
PROLIFIC_STUDY_INSTANCE = None

# Keyword Highlights File Data
@dataclass(frozen=True)
class HighlightSchema:
    """
    Data class for highlight schema information.

    This class represents a highlight schema with a label and schema name.
    It's used for organizing highlight data and ensuring consistent
    color assignments across the annotation interface.
    """
    label: str
    schema: str

    def __hash__(self):
        return hash((self.label, self.schema))

# Global emphasis corpus to schemas mapping
emphasis_corpus_to_schemas = defaultdict(set)

# Keyword highlight patterns loaded from TSV file
# List of dicts: {pattern: str, regex: compiled_regex, label: str, schema: str}
keyword_highlight_patterns = []

# Keyword highlight settings (probabilities, random word config)
# These control randomization and caching behavior for keyword highlights
keyword_highlight_settings = {
    'keyword_probability': 1.0,        # Probability of showing a matched keyword (0.0-1.0)
    'random_word_probability': 0.0,    # Probability of highlighting random words (disabled by default)
    'random_word_label': 'distractor', # Label for random word highlights
    'random_word_schema': 'keyword',   # Schema for random word highlights
}

def get_keyword_highlight_patterns():
    """Get the current keyword highlight patterns list."""
    logger.debug(f"[get_keyword_highlight_patterns] Returning {len(keyword_highlight_patterns)} patterns")
    return keyword_highlight_patterns

def get_keyword_highlight_settings():
    """Get the current keyword highlight settings."""
    return keyword_highlight_settings

# Response Highlight Class
@dataclass(frozen=True)
class SuggestedResponse:
    """
    Data class for suggested response information.

    This class represents a suggested response with a name and label.
    It's used for AI-generated suggestions and pre-filled annotation values.
    """
    name: str
    label: str

    def __hash__(self):
        return hash((self.name, self.label))

# Color palette for annotation interface
COLOR_PALETTE = [
    "rgb(179,226,205)",
    "rgb(253,205,172)",
    "rgb(203,213,232)",
    "rgb(244,202,228)",
    "rgb(230,245,201)",
    "rgb(255,242,174)",
    "rgb(241,226,204)",
    "rgb(204,204,204)",
    "rgb(102, 197, 204)",
    "rgb(246, 207, 113)",
    "rgb(248, 156, 116)",
    "rgb(220, 176, 242)",
    "rgb(135, 197, 95)",
    "rgb(158, 185, 243)",
    "rgb(254, 136, 177)",
    "rgb(201, 219, 116)",
    "rgb(139, 224, 164)",
    "rgb(180, 151, 231)",
    "rgb(179, 179, 179)",
]

# Mapping the base html template str to the real file
# REMOVED: template_dict is no longer needed since we use hardcoded template paths

class ActiveLearningState:
    """
    A class for maintaining state on active learning.

    This class tracks active learning selection types and update rounds
    to ensure proper coordination between active learning cycles and
    user assignment updates.
    """

    def __init__(self):
        """Initialize the active learning state tracker."""
        self.id_to_selection_type = {}
        self.id_to_update_round = {}
        self.cur_round = 0

    def update_selection_types(self, id_to_selection_type):
        """
        Update the selection types for active learning.

        Args:
            id_to_selection_type: Dictionary mapping instance IDs to selection types
        """
        self.cur_round += 1

        for iid, st in id_to_selection_type.items():
            self.id_to_selection_type[iid] = st
            self.id_to_update_round[iid] = self.cur_round

#: How long a signed-in session may sit idle before it is cleared. Overridable
#: with ``session_timeout_minutes``; eight hours is one working day, which is
#: the unit an annotation shift is actually measured in.
#:
#: This used to be one minute, and nobody was ever signed out, because the gate
#: below never ran (see :func:`before_request`). Two defects cancelling: the
#: moment the gate was fixed, a one-minute timeout would have evicted every
#: annotator mid-item.
DEFAULT_SESSION_TIMEOUT_MINUTES = 8 * 60
SESSION_TIMEOUT = timedelta(minutes=DEFAULT_SESSION_TIMEOUT_MINUTES)


def get_session_timeout() -> timedelta:
    """The configured idle-session timeout."""
    try:
        minutes = float(config.get("session_timeout_minutes",
                                   DEFAULT_SESSION_TIMEOUT_MINUTES))
    except (TypeError, ValueError):
        return SESSION_TIMEOUT
    return timedelta(minutes=minutes) if minutes > 0 else SESSION_TIMEOUT


def _read_cached_template_text(path: str) -> str:
    """Read a generated template file with a lightweight mtime cache."""
    if not path:
        return ""

    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return ""

    cached = _FRONTEND_TEMPLATE_TEXT_CACHE.get(path)
    if cached and cached[0] == mtime:
        return cached[1]

    try:
        with open(path, "rt", encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return ""

    _FRONTEND_TEMPLATE_TEXT_CACHE[path] = (mtime, text)
    return text


def _resolve_generated_template_path(html_file: str) -> str:
    """Resolve ``config['site_file']`` (a bare filename) to the absolute path of
    the generated template on disk.

    The generated template lives under ``<site_dir>/generated/<site_file>``, but
    ``config['site_file']`` is stored as just the filename (Jinja resolves it via
    its template search path). The server ``chdir``s into ``task_dir`` at startup,
    so reading the bare name with ``open()`` would fail and silently disable every
    page-template-gated frontend asset. Resolving against the (absolute) site_dir
    makes asset detection work regardless of the process CWD.
    """
    if not html_file:
        return html_file
    if os.path.isabs(html_file) and os.path.exists(html_file):
        return html_file
    from potato.server_utils.generated_templates import (
        resolve_generated_templates_dir)

    site_dir = config.get("site_dir") or ""
    if site_dir:
        candidate = os.path.join(
            resolve_generated_templates_dir(site_dir, create=False), html_file)
        if os.path.exists(candidate):
            return candidate
    return html_file


# Authoritative mapping from asset key to the HTML markers that trigger loading.
# Tests verify these markers appear in the actual schema/display generators,
# so adding a new generator or renaming a CSS class will cause a test failure
# rather than a silent asset-loading miss.
FRONTEND_ASSET_MARKERS: dict[str, tuple[str, ...]] = {
    "listening_test": ('data-annotation-type="listening_test"',),
    # Multichannel microscopy. Loads OpenSeadragon too when deep zoom did not.
    "microscopy": ('data-annotation-type="microscopy"',),
    # Viewer displays (protein_structure, genome_locus) and the viewer_selection
    # scheme. Only the framework and adapters load here; each viewer fetches
    # its library (3Dmol.js, igv.js, Mol*) itself when it mounts.
    "viewer_display": ('class="potato-viewer', 'data-annotation-type="viewer_selection"'),
    # time_series display + interval_label scheme (uPlot itself loads with the viewer).
    "time_series": ('data-viewer-kind="time_series"', 'data-annotation-type="interval_label"'),
    # chemical_structure scheme and molecule display: OpenChemLib (an ES
    # module, imported when the editor or drawing mounts) and RDKit.js.
    "chemistry": ('data-annotation-type="chemical_structure"', 'data-viewer-kind="molecule"'),
    # spectrum display + peak_picking scheme (Plotly loads when the viewer mounts).
    "spectrum": ('data-viewer-kind="spectrum"', 'data-annotation-type="peak_picking"'),
    # fits_cutout display (astronomy). Plotly loads only for an item with a light curve.
    "fits_cutout": ('data-viewer-kind="fits_cutout"',),
    "spectrogram_annotation": ('data-annotation-type="spectrogram_annotation"',),
    # Maps. OpenLayers is ~900 KB, so only a page with a map pays for it.
    "geo_annotation": ('data-annotation-type="geo_annotation"',),
    # Gene model curation: an SVG editor, no library.
    "gene_model": ('data-annotation-type="gene_model"',),
    # Typed math answers. MathLive itself loads when the first field boots.
    "math_input": ('data-annotation-type="math_input"',),
    # Graphs. Cytoscape.js itself loads when the first graph boots.
    "graph_annotation": ('data-annotation-type="graph_annotation"',),
    # Phylogenetic trees. underscore and phylotree.js load when the first tree boots.
    "phylo_tree": ('data-annotation-type="phylo_tree"',),
    # Web session replays. rrweb-player loads inside /web_replay/frame only.
    "web_replay": ('data-annotation-type="web_replay"',),
    # Alignments. The Nightingale bundle is imported when the first one boots.
    "sequence_alignment": ('data-annotation-type="sequence_alignment"',),
    # Vega-Lite charts. The libraries load inside /vega_chart/frame only.
    "vega_chart": ('class="vega-chart-display"',),
    # Music scores. Verovio (fetched) loads when the first score boots.
    "music_score": ('data-annotation-type="music_score"',),
    "ego_network": ('data-annotation-type="ego_network"',),
    # Cultural domain analysis: free lists and triad tests share one gate.
    "cultural_domain": ('data-annotation-type="free_list"', 'data-annotation-type="triad_test"'),
    # Two-dimensional rating pad (valence x arousal and the like).
    "affect_grid": ('data-annotation-type="affect_grid"',),
    # price_list, bdm and belief_elicitation share one script and stylesheet.
    "incentive_elicitation": ('data-annotation-type="price_list"', 'data-annotation-type="bdm"',
                              'data-annotation-type="belief_elicitation"'),
    "interlinear_gloss": ('data-annotation-type="interlinear_gloss"',),
    "image_annotation": ("image-annotation-container",),
    # Interactive segmentation, keyed on the tool button the schema renders.
    # Gated separately from image_annotation because the ONNX runtime is a
    # 13 MB fetch that a project drawing only boxes should never pay for.
    "segmentation": ('data-tool="sam"',),
    # Text-prompt detection, keyed on the prompt box. Separate from
    # `segmentation` because the two models are independent — a project can
    # have either, both, or neither — and this one is a 145 MB fetch.
    "text_prompt": ("data-text-prompt",),
    # Deep zoom. Gated separately from image_annotation because OpenSeadragon
    # is a 277 KB download that a project annotating ordinary photographs must
    # not pay for.
    "deepzoom": ("deepzoom-host",),
    # 3D point cloud annotation. Gated separately from image_annotation
    # because three.js is a 670 KB download that a 2D project must not pay for.
    "spatial_annotation": ("pointcloud-annotation-container",),
    # 3D medical volumes (DICOM, NIfTI).
    "volume_annotation": ("volume-annotation-container",),
    # NiiVue, the 3D engine: only for schemes that opt in (engine: niivue).
    "niivue": ('data-vol-engine="niivue"',),
    # Depth maps. A display type rather than a schema, so the marker comes from
    # the display's own wrapper.
    "depth_map": ("depth-display",),
    # Embodied robot episodes: synchronized video plus time-series lanes.
    "episode_annotation": ("episode-annotation-container",),
    # World-model rollout evaluation: frame-locked video panels.
    "rollout_evaluation": ("rollout-eval-container",),
    # Grounding evaluation. Needs the image annotation assets too, but those
    # are gated on their own marker and a grounding project always renders an
    # image_annotation schema beside this one.
    "grounding_eval": ("grounding-eval-container",),
    "region_caption": ("region-caption-container",),
    "audio_annotation": ("audio-annotation-container",),
    "video_annotation": ("video-annotation-container",),
    "span_link": ("span-link-container",),
    "event_annotation": ("event-annotation-container",),
    "multi_document_event": ('data-annotation-type="multi_document_event"', "mde-container"),
    "coreference": ('data-annotation-type="coreference"', "coref-chain-panel"),
    # The display emits `conv-tree`; the `tree_annotation` *scheme* emits
    # `tree-ann-container` and needs the same script. Keyed on the display alone,
    # a tree_annotation scheme in a project whose display was something else
    # loaded no JS at all -- no node selection, no path building, nothing.
    "conversation_tree": ("conv-tree", "tree-ann-container"),
    # Per-segment/per-node question forms. Audio and video emit this template
    # for `segment_schemes`, tree_annotation for `node_scheme`.
    "segment_questions": ("segment-questions-template",),
    "tracking": ("tracking-panel", "tracking-overlay", "tracking-controls-group"),
    "triage": ('class="annotation-form triage"', 'data-annotation-type="triage"', "triage-container"),
    "tiered_annotation": ("tiered-annotation-container",),
    "document_bbox": ("document-bbox-mode", "document-bbox-container", "document-bbox-canvas"),
    "pdf_bbox": ("pdf-bbox-mode", "pdf-bbox-container", "pdf-bbox-canvas"),
    "pdf_link": ("pdf-link-mode",),
    # Plain PDF.js viewer: the default annotation_mode ("span") for a PDF
    # display. Marker matches the class pdf_display._render_pdfjs emits.
    "pdf_viewer": ("pdf-plain-mode",),
    "web_agent_viewer": ('class="web-agent-viewer"', 'class="live-agent-viewer"'),
    "web_agent_playback": ('data-auto-playback="true"',),
    "web_agent_recorder": ("web-agent-recorder",),
    "live_coding_agent": ("live-coding-agent-viewer",),
    # Per-class show/hide is shared across modalities. Keyed on the label-button
    # convention that image and video annotation already render identically, so
    # any surface adopting that markup gets the feature without new wiring.
    "label_visibility": ("label-btn",),
    # Per-turn schema binding: the anchor form's hidden input (a scheme, so in
    # the page template) and the per-turn slots (in the display).
    "turn_annotations": ("turn-anno-hidden", "turn-anno-slot"),
    # multi_agent_discussion display: the legend chips are all its script acts
    # on, but its stylesheet is gated on this key too, and a discussion with a
    # single speaker renders no legend -- so the display's own wrapper counts.
    "multi_agent_discussion": ("mad-legend-chip", 'class="multi-agent-discussion"'),
    "audio_dialogue": ('class="audio-dialogue"',),
    # agent_trace display's sub-agent run tree.
    "run_tree": ('class="run-tree"',),
    # span schemes configured with entity_linking.
    "entity_linking": ("data-entity-linking",),
    # span schemes configured with per-span `attributes` (a claim's stance).
    "span_attributes": ("data-span-attributes",),
    # Ontology-backed labels (`label_source` on radio/multiselect/span/image).
    "ontology_picker": ('data-ontology-picker="true"',),
    # Stylesheet-only keys: these displays have no script of their own.
    # `class="spreadsheet-` covers the table wrapper and its error state;
    # the live coding-agent display reuses the coding-trace wrapper class.
    "spreadsheet_display": ('class="spreadsheet-',),
    "coding_trace": ("coding-trace-display", "coding-trace-empty"),
}

# What the marker scan ignores: comments, script elements, and the tags that
# load assets. The page template carries every gated `<script src=...>` inside
# its own `{% if %}` blocks, so a marker that is also a file name
# (`pdf-link-mode`, `web-agent-recorder`, `live-coding-agent-viewer`) matched
# its own include and was on for every page; `label-btn` matched a template
# comment. Four bundles loaded on every page because of it.
#
# Inline scripts go too: a marker there is code looking for the element, not
# the element. process_reward's `querySelector('.live-coding-agent-viewer')`
# loaded the viewer on every process-reward page, and audio's
# `querySelectorAll('.label-btn')` loaded label-visibility.js on audio pages
# that render no label buttons.
_ASSET_SCAN_NOISE = re.compile(
    r"\{#.*?#\}"                                   # Jinja comments
    r"|<!--.*?-->"                                  # HTML comments
    r"|<script\b[^>]*>.*?</script>"                 # scripts, external and inline
    r"|<link\b[^>]*>",                             # stylesheets, prefetch hints
    re.DOTALL | re.IGNORECASE,
)

_ASSET_SCAN_TEXT_CACHE: dict[str, tuple[str, str]] = {}


def _asset_scan_text(html: str) -> str:
    """``html`` with comments and asset-loading tags removed, for marker scans."""
    if not html:
        return ""
    return _ASSET_SCAN_NOISE.sub(" ", html)


def _cached_asset_scan_text(path: str) -> str:
    """Scan text of a template file, cached against its raw text."""
    raw = _read_cached_template_text(path)
    cached = _ASSET_SCAN_TEXT_CACHE.get(path)
    if cached is not None and cached[0] is raw:
        return cached[1]
    stripped = _asset_scan_text(raw)
    _ASSET_SCAN_TEXT_CACHE[path] = (raw, stripped)
    return stripped


def _detect_frontend_assets_for_page(html_file: str, display_html: str = "") -> dict[str, bool]:
    """
    Detect which frontend assets are needed for the current page only.

    This avoids loading every specialized bundle just because some other phase
    in the overall task config happens to use it.
    """
    page_html = _cached_asset_scan_text(_resolve_generated_template_path(html_file))
    combined_html = f"{page_html}\n{_asset_scan_text(display_html or '')}"

    def has_any(*markers: str) -> bool:
        return any(marker in combined_html for marker in markers)

    detected = {key: has_any(*markers) for key, markers in FRONTEND_ASSET_MARKERS.items()}

    # span_link also loads when coreference is present
    detected["span_link"] = detected["span_link"] or detected["coreference"]

    return detected


# Extensions worth warming the HTTP cache for. Text is not here: it arrives in
# the page itself, so there is nothing to prefetch.
_PREFETCHABLE_SUFFIXES = (
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".svg",
    ".mp3", ".wav", ".ogg", ".m4a", ".flac",
    ".mp4", ".webm", ".mov", ".mkv",
    ".pdf",
)

# Several media fields on one item are normal (a video plus its poster frame);
# a hundred are not. Cap it so a wide table cannot flood the connection pool
# and slow down the page the annotator is actually looking at.
_MAX_PREFETCH_URLS = 4


def _looks_prefetchable(value) -> bool:
    if not isinstance(value, str) or len(value) > 2048:
        return False
    candidate = value.split("?", 1)[0].split("#", 1)[0].strip().lower()
    if not candidate:
        return False
    if not (candidate.startswith(("/", "http://", "https://"))):
        return False
    return candidate.endswith(_PREFETCHABLE_SUFFIXES)


def _next_instance_prefetch_urls(user_state) -> list:
    """Media URLs on the instance the annotator will see next.

    Navigation is a full page reload, so a JS-side prefetch would be thrown
    away. Emitting ``<link rel="prefetch">`` instead warms the *HTTP* cache,
    which survives the reload — that is the whole mechanism.

    Returns [] for anything unexpected. A prefetch is an optimisation; it must
    never be the reason a page fails to render.
    """
    try:
        ordering = getattr(user_state, "instance_id_ordering", None)
        index = getattr(user_state, "current_instance_index", -1)
        if not ordering or index < 0 or index + 1 >= len(ordering):
            return []

        ism = get_item_state_manager()
        next_id = ordering[index + 1]
        if not ism.has_item(next_id):
            return []

        # Only fields the page may see: a listening test's files are private.
        data = _strip_cloze_answers(ism.get_item(next_id).get_data() or {})
        urls = []
        for value in data.values():
            if _looks_prefetchable(value):
                if value not in urls:
                    urls.append(value)
                if len(urls) >= _MAX_PREFETCH_URLS:
                    break
        return urls
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug(f"Skipping media prefetch: {exc}")
        return []


def _apply_annotation_filter(items: list, filter_config: dict, id_key: str) -> list:
    """
    Filter items based on prior annotation decisions.

    This enables chaining annotation tasks, e.g., triage -> full annotation.

    Args:
        items: List of data items to filter
        filter_config: Configuration dict with:
            - annotation_dir: Path to annotation_output directory
            - schema: Name of the annotation schema to filter by
            - value: Value(s) to filter for (string or list)
            - invert: If True, return items that DON'T match (optional)
            - rule: majority (default), any, or all -- how several
              annotators decide
            - database: the earlier task's ``database`` block, when it
              stored annotator state in MySQL
        id_key: Key in items containing the instance ID

    Returns:
        Filtered list of items
    """
    from potato.filter_by_annotation import (filter_loaded_items,
                                             load_annotations_from_dir)

    annotation_dir = filter_config.get("annotation_dir")
    schema_name = filter_config.get("schema")
    filter_value = filter_config.get("value")
    invert = filter_config.get("invert", False)

    if not annotation_dir:
        logger.warning("filter_by_prior_annotation missing 'annotation_dir', skipping filter")
        return items
    if not schema_name:
        logger.warning("filter_by_prior_annotation missing 'schema', skipping filter")
        return items
    if not filter_value:
        logger.warning("filter_by_prior_annotation missing 'value', skipping filter")
        return items

    # Normalize filter_value to a set
    if isinstance(filter_value, str):
        filter_values = {filter_value}
    else:
        filter_values = set(filter_value)

    # Load prior annotations
    # The earlier task's state is in MySQL when the filter names its database.
    prior_db = filter_config.get("database")
    annotations = load_annotations_from_dir(
        annotation_dir, {"database": prior_db} if isinstance(prior_db, dict) else None)
    logger.debug(f"Loaded prior annotations for {len(annotations)} instances")

    return filter_loaded_items(items, annotations, schema_name, filter_values,
                               id_key=id_key, invert=invert,
                               rule=filter_config.get("rule", "majority"))


def load_instance_data(config: dict):
    """
    Load instance data from the files specified in the config.

    This function reads annotation data from various file formats (JSON, CSV, TSV, JSONL)
    and populates the ItemStateManager with the data. It handles different data structures
    and validates that required fields are present.

    Supports multiple data loading modes:
    1. data_files: List of local file paths (traditional mode)
    2. data_sources: Extended sources including URLs, cloud storage, databases
    3. data_directory: Watch a directory for files (handled separately)

    Args:
        config: Configuration dictionary containing data file paths and item properties

    Side Effects:
        - Populates ItemStateManager with loaded data
        - Validates data structure and required fields
        - Logs loading progress and statistics

    Raises:
        Exception: If file format is unsupported or required fields are missing
    """
    ism = get_item_state_manager()

    # Where to look in the JSON item object for the text to annotate
    text_key = config["item_properties"]["text_key"]
    id_key = config["item_properties"]["id_key"]

    # data_sources and data_files work together, as the docs say: the files
    # load first, then the sources. With data_sources set, data_files used
    # to be ignored without a word.
    has_sources = bool(config.get("data_sources"))
    if has_sources and not (config.get("data_files")
                            or _batch_assignment_data_file_entries(config)):
        _load_from_data_sources(config, ism, id_key, text_key)
        return

    data_files = list(config.get("data_files", []))
    seen_data_files = {
        _data_file_entry_identity(data_file_entry, config.get("task_dir", "."))
        for data_file_entry in data_files
    }
    for data_file_entry in _batch_assignment_data_file_entries(config):
        key = _data_file_entry_identity(data_file_entry, config.get("task_dir", "."))
        if key not in seen_data_files:
            data_files.append(data_file_entry)
            seen_data_files.add(key)

    if not data_files:
        # No data_files, might use data_directory which is handled elsewhere
        logger.debug("No data_files configured, skipping file-based loading")
        return

    logger.debug("Loading data from %d files" % (len(data_files)))

    for data_file_entry in data_files:
        # Support both string paths and dict configs
        if isinstance(data_file_entry, dict):
            data_fname = data_file_entry.get("path")
            filter_config = data_file_entry.get("filter_by_prior_annotation")
            encoding = data_file_entry.get("encoding", "utf-8")
        else:
            data_fname = data_file_entry
            filter_config = None
            encoding = "utf-8"

        if not data_fname:
            logger.warning(f"Skipping data_files entry with no path: {data_file_entry}")
            continue
        # Lower-cased: Excel on Windows writes `.CSV`, and data_sources and
        # data_directory already accept it.
        fmt = data_fname.split(".")[-1].lower()
        if fmt not in ["csv", "tsv", "json", "jsonl", "parquet"]:
            raise Exception("Unsupported input file format %s for %s" % (fmt, data_fname))

        logger.debug("Reading data from " + data_fname)

        if fmt in ["json", "jsonl"]:
            # Handle JSON and JSONL formats
            # Try parsing as a JSON array first, fall back to JSON Lines
            # The same parser the data_sources and data_directory paths use,
            # so a file loads identically whichever key names it.
            from potato.data_sources.parsing import read_text, parse_json_records
            raw = read_text(data_fname, encoding)

            if fmt == "json":
                items = parse_json_records(raw, data_fname, json_array=True)
            else:
                # One JSON object per line; a line holding an array is not an
                # item, so do not expand it here.
                items = []
                for line_no, line in enumerate(raw.splitlines()):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        items.append(json.loads(line))
                    except json.JSONDecodeError as e:
                        raise ValueError(
                            f"Invalid JSON at line {line_no+1} in {data_fname}: {e}"
                        ) from e

            # Apply filter_by_prior_annotation if configured
            if filter_config:
                items = _apply_annotation_filter(items, filter_config, id_key)
                logger.info(f"Filtered to {len(items)} items based on prior annotations")

            for item_no, item in enumerate(items):
                if not isinstance(item, dict):
                    raise ValueError(f"Expected JSON object at item {item_no+1} in {data_fname}, got {type(item).__name__}")

                # Validate that the ID key exists in the item
                if id_key not in item:
                    raise KeyError(f"ID key '{id_key}' not found in item {item_no+1}")

                if item[id_key] is None or str(item[id_key]).strip() == "":
                    raise ValueError(f"Empty ID key '{id_key}' in item {item_no+1} in {data_fname}")
                instance_id = str(item[id_key]) # Ensure ID is string

                # Check for duplicate IDs
                if ism.has_item(instance_id):
                    raise ValueError(
                        f"Duplicate instance ID '{instance_id}' found at item {item_no+1} "
                        f"in {data_fname}. Item IDs must be unique across every data "
                        f"file, including the files of different batch groups or "
                        f"conditions; give the same stimulus a distinct ID in each list "
                        f"(for example 'h1_a' and 'h1_b').")

                # Validate text key exists if required
                if text_key not in item:
                    logger.warning(f"Text key '{text_key}' not found in item with ID '{instance_id}'")

                ism.add_item(instance_id, item)

            line_no = len(items)
        elif fmt == "parquet":
            import pyarrow.parquet as pq

            table = pq.read_table(data_fname)
            df = table.to_pandas()

            if id_key not in df.columns:
                raise KeyError(f"ID column '{id_key}' not found in file {data_fname}")
            if text_key not in df.columns:
                logger.warning(f"Text column '{text_key}' not found in file {data_fname}")

            df[id_key] = df[id_key].astype(str)

            if df[id_key].duplicated().any():
                dupes = df[id_key][df[id_key].duplicated()].tolist()
                raise ValueError(f"Duplicate instance IDs found in {data_fname}: {dupes}")

            existing_dupes = [id for id in df[id_key] if ism.has_item(id)]
            if existing_dupes:
                raise ValueError(f"Instance IDs in {data_fname} conflict with existing IDs: {existing_dupes}")

            if text_key in df.columns:
                df = df.astype({text_key: str})

            items = df.to_dict('records')

            if filter_config:
                items = _apply_annotation_filter(items, filter_config, id_key)
                logger.info(f"Filtered to {len(items)} items based on prior annotations")

            for item in items:
                instance_id = item[id_key]
                ism.add_item(instance_id, item)

            line_no = len(items)
        else:
            # Every cell verbatim, as a string. pandas' type guessing turned
            # id 007 into 7, the text "NA" into "nan", and an id column with
            # one blank cell into "1.0", "2.0", "nan"; its CSV quoting rules,
            # applied to TSV, merged rows after a cell starting with '"'.
            from potato.data_sources.parsing import read_text, parse_delimited
            sep = "," if fmt == "csv" else "\t"
            items = parse_delimited(read_text(data_fname, encoding), sep, data_fname)

            if items and id_key not in items[0]:
                raise KeyError(f"ID column '{id_key}' not found in file {data_fname}")
            if items and text_key not in items[0]:
                logger.warning(f"Text column '{text_key}' not found in file {data_fname}")

            seen_ids = set()
            for row_no, item in enumerate(items, 2):
                instance_id = item[id_key]
                if instance_id.strip() == "":
                    raise ValueError(f"Empty ID in column '{id_key}' at row {row_no} of {data_fname}")
                if instance_id in seen_ids:
                    raise ValueError(f"Duplicate instance IDs found in {data_fname}: ['{instance_id}']")
                seen_ids.add(instance_id)

            existing_dupes = [i for i in seen_ids if ism.has_item(i)]
            if existing_dupes:
                raise ValueError(f"Instance IDs in {data_fname} conflict with existing IDs: {sorted(existing_dupes)}")

            # Apply filter_by_prior_annotation if configured
            if filter_config:
                items = _apply_annotation_filter(items, filter_config, id_key)
                logger.info(f"Filtered to {len(items)} items based on prior annotations")

            # Add items to state manager
            for item in items:
                ism.add_item(item[id_key], item)

            line_no = len(items)

        # If the admin didn't specify a subset, have the user annotate all instances
        # (or unlimited when a dynamic source can add more at runtime — see F-037).
        max_annotations_per_user = _default_max_annotations_per_user(config, ism)
        get_user_state_manager().set_max_annotations_per_user(max_annotations_per_user)

        logger.debug("Loaded %d instances from %s" % (line_no, data_fname))

    if has_sources:
        _load_from_data_sources(config, ism, id_key, text_key)

    # If BWS config is present, generate tuples from pool items
    bws_config = config.get("bws_config")
    if bws_config:
        from potato.bws_tuple_generator import BwsTupleGenerator

        # Collect all loaded pool items
        pool_items = [item.get_data() for item in ism.items()]

        # Store pool items for scoring later
        config["_bws_pool_items"] = [dict(item) for item in pool_items]

        generator = BwsTupleGenerator(
            pool_items=pool_items,
            id_key=id_key,
            text_key=text_key,
            tuple_size=bws_config.get("tuple_size", 4),
            num_tuples=bws_config.get("num_tuples"),
            seed=bws_config.get("seed", 42),
            min_item_appearances=bws_config.get("min_item_appearances"),
        )
        generator.validate()
        tuples = generator.generate()

        # Clear pool items and replace with generated tuples
        ism.clear()
        for t in tuples:
            ism.add_item(str(t[id_key]), t)

        # Update max annotations per user for the new tuple count
        max_annotations_per_user = config.get(
            "max_annotations_per_user", len(ism.get_instance_ids())
        )
        get_user_state_manager().set_max_annotations_per_user(max_annotations_per_user)

        logger.info(f"BWS: Replaced {len(pool_items)} pool items with {len(tuples)} tuples")

    # A bws scheme with options_field: say once which items have nothing to show.
    from potato.server_utils.bws_options import check_items as _check_bws_items
    _check_bws_items(config, ism.items())

    # If IBWS config is present, initialize iterative BWS manager and generate round 1 tuples
    ibws_config = config.get("ibws_config")
    if ibws_config:
        from potato.ibws_manager import init_ibws_manager

        # Collect all loaded pool items
        pool_items = [item.get_data() for item in ism.items()]

        # Store pool items for scoring
        config["_bws_pool_items"] = [dict(item) for item in pool_items]

        # Initialize IBWS manager
        ibws_mgr = init_ibws_manager(config, pool_items, id_key, text_key)

        # Generate round 1 tuples
        round1_tuples = ibws_mgr.generate_round_tuples()

        # Clear pool items and replace with round 1 tuples
        ism.clear()
        for t in round1_tuples:
            ism.add_item(str(t[id_key]), t)

        # Set unlimited annotations — IBWS manager controls completion
        get_user_state_manager().set_max_annotations_per_user(-1)

        logger.info(
            f"IBWS: Initialized with {len(pool_items)} pool items, "
            f"generated {len(round1_tuples)} round-1 tuples"
        )

    # active_pairs: the loaded items are the pool; annotators see pairs of
    # them, generated round by round (potato/active_pairs.py).
    if config.get("active_pairs"):
        from potato import active_pairs
        pool_items = [dict(item.get_data()) for item in ism.items()]
        manager = active_pairs.init_manager(config, pool_items, id_key, text_key,
                                            model=active_pairs.decision_model(config))
        # Round 1 is written down the first time and reused after a restart:
        # regenerating it from the seed would remap stored judgments if the
        # pool or the settings changed in between.
        from potato.server_utils.config_module import ConfigValidationError
        try:
            stored = active_pairs.load_round_one(config)
            if stored is None and active_pairs.judged_round_one_on_disk(config):
                raise ValueError(
                    "active_pairs: annotators have judged round-1 pairs but "
                    f"{active_pairs.round_one_path(config)} is missing, so round 1 cannot be "
                    "rebuilt as it was. Restore the task's .potato directory (it is not copied "
                    "with the project by default).")
            round1 = manager.first_round(stored)
        except ValueError as exc:
            raise ConfigValidationError(str(exc)) from None
        if not stored:
            active_pairs.save_round_one(config, manager)
        ism.clear()
        for pair in round1:
            ism.add_item(str(pair[id_key]), pair)
        get_user_state_manager().set_max_annotations_per_user(-1)
        logger.info("active_pairs: %d pool items, %d round-1 pairs", len(pool_items),
                    len(round1))

    # For each item, render the text to display in the UI ahead of time.
    _render_displayed_text(text_key)


def _data_file_entry_identity(data_file_entry, task_dir: str = ".") -> str:
    if isinstance(data_file_entry, dict):
        data_file_entry = data_file_entry.get("path", "")
    path = str(data_file_entry)
    if path and not os.path.isabs(path):
        path = os.path.join(task_dir, path)
    return os.path.normcase(os.path.abspath(os.path.normpath(path)))


def _batch_assignment_data_file_entries(config: dict) -> list:
    batch_config = config.get("batch_assignment")
    if not isinstance(batch_config, dict):
        return []

    entries = []
    for group in batch_config.get("groups") or []:
        if not isinstance(group, dict):
            continue
        data_file = group.get(
            "data_file",
            group.get("input_data_file", group.get("input_file")),
        )
        if data_file:
            entries.append(_resolve_batch_assignment_data_file_entry(config, data_file))
    return entries


def _resolve_batch_assignment_data_file_entry(config: dict, data_file_entry):
    task_dir = config.get("task_dir", ".")

    if isinstance(data_file_entry, dict):
        resolved_entry = dict(data_file_entry)
        path = resolved_entry.get("path")
        if isinstance(path, str) and path and not os.path.isabs(path):
            resolved_entry["path"] = os.path.normpath(os.path.join(task_dir, path))
        return resolved_entry

    if isinstance(data_file_entry, str) and data_file_entry and not os.path.isabs(data_file_entry):
        return os.path.normpath(os.path.join(task_dir, data_file_entry))
    return data_file_entry


def _has_live_ingestion_source(config: dict) -> bool:
    """
    True when any enabled data source polls for rows added at runtime.

    Args:
        config: Application configuration

    Returns:
        True if at least one enabled data_sources entry has
        ``live_ingestion.enabled``
    """
    for source in (config.get("data_sources") or []):
        if not isinstance(source, dict):
            continue
        if source.get("enabled", True) is False:
            continue
        live = source.get("live_ingestion")
        if isinstance(live, dict) and live.get("enabled"):
            return True
    return False


def _start_live_ingestion(config: dict) -> None:
    """
    Start the background poll workers for live data sources.

    Called from ``configure_app()``, i.e. after the initial data load and
    after user state has been restored. Failures are logged, never fatal: a
    database that is unreachable at boot must not stop the annotation server
    from serving the items it already has.
    """
    # Flask's reloader runs the module twice; only the child (WERKZEUG_RUN_MAIN
    # == "true") should own the poll threads, or every insert gets fetched by
    # two workers in two separate item pools.
    if os.environ.get("WERKZEUG_RUN_MAIN") == "false":
        logger.debug("Skipping live ingestion start in the reloader parent process")
        return

    try:
        from potato.data_sources import get_data_source_manager
        manager = get_data_source_manager()
        if manager is None:
            logger.warning(
                "live_ingestion is configured but the DataSourceManager is not "
                "initialized; no pollers started"
            )
            return

        for index, source in enumerate(config.get("data_sources") or []):
            if not isinstance(source, dict):
                continue
            live = source.get("live_ingestion")
            if isinstance(live, dict) and live.get("enabled") and not (
                source.get("id") or source.get("source_id")
            ):
                logger.warning(
                    "data_sources[%d] enables live_ingestion but has no explicit "
                    "'id'. The auto-generated id encodes the list position, so "
                    "reordering data_sources would point this source's stored "
                    "cursor at a different table. Set an explicit id.",
                    index,
                )

        started = manager.start_live_ingestion()
        if started:
            logger.info("Started %d live ingestion worker(s)", started)
            logger.warning(
                "Live ingestion assumes a SINGLE server process. Potato keeps "
                "its item pool in memory per process, so running under multiple "
                "workers (e.g. gunicorn -w N) gives each one its own pool, its "
                "own poller, and no cross-process deduplication."
            )

        import atexit
        atexit.register(manager.stop_live_ingestion)

    except Exception as e:
        logger.error("Failed to start live ingestion: %s", e, exc_info=True)


def _default_max_annotations_per_user(config: dict, ism) -> int:
    """
    Resolve the default per-user annotation quota.

    When ``max_annotations_per_user`` is explicitly configured, honor it.
    Otherwise the historical default is "annotate everything" = the instance
    count. But that count is frozen at load time, so when a DYNAMIC data source
    can add items at runtime (trace ingestion, directory watching, live database
    ingestion), freezing the cap means later-added items exceed every user's
    quota and are never assigned to any annotator (F-037). In that case default
    to unlimited (-1) instead, so the live ``remaining_instance_ids`` pool stays
    fully assignable.
    """
    has_live_ingestion = _has_live_ingestion_source(config)

    configured = config.get("max_annotations_per_user")
    if configured is not None:
        if has_live_ingestion and configured >= 0:
            logger.warning(
                "max_annotations_per_user is set to %s while live database "
                "ingestion is enabled. Each annotator will stop receiving items "
                "after %s, including newly ingested ones. Remove the setting (or "
                "set it to -1) to keep the live pool fully assignable.",
                configured, configured,
            )
        return configured

    from potato.evaluators.specs import scheme_problem as spec_scheme_problem
    from potato.curation.issue_discovery import scheme_problem as issue_scheme_problem
    from potato.redteam.review import takes_review_items
    dynamic_source = bool(
        (config.get("trace_ingestion") or {}).get("enabled")
        or config.get("watch_data_directory")
        or has_live_ingestion
        # Red-team attacks, a spec's rules, or discovered issues are sent here
        # for review while the server runs.
        or takes_review_items(config)
        or spec_scheme_problem(config) is None
        or issue_scheme_problem(config) is None
    )
    if dynamic_source:
        return -1
    return len(ism.get_instance_ids())


def _render_displayed_text(text_key: str) -> None:
    """
    Render the displayed text for all items.

    This processes the text_key field to generate the displayed_text
    that will be shown in the annotation UI.

    Args:
        text_key: The key in item data containing the text to display
    """
    unusable = []
    whitespace_carrying = []
    declares_display = bool(config.get("instance_display"))

    for item in get_item_state_manager().items():
        item_data = item.get_data()

        # Validate text key exists before rendering
        if text_key in item_data:
            raw = item_data[text_key]
            if raw is None or isinstance(raw, (int, float, bool)):
                unusable.append((item.get_id(), type(raw).__name__))
            elif (not declares_display and isinstance(raw, str)
                  and ("\t" in raw or "  " in raw)):
                whitespace_carrying.append(item.get_id())
            item_data["displayed_text"] = get_displayed_text(raw)
        else:
            item_data["displayed_text"] = ""
            logger.warning(f"No text found for item {item.get_id()}, using empty string")

    _warn_about_unusable_text(text_key, unusable, whitespace_carrying)


def _warn_about_unusable_text(text_key, unusable, whitespace_carrying) -> None:
    """Name the rows whose text will not display as the author wrote it.

    Two separate problems, both previously silent:

    * A null or numeric `text_key` used to raise a TypeError out of `re.sub`
      with no id, no field and no file in the traceback. It now renders as
      empty or as the number, and the ids are named here once.

    * The default rendering path collapses runs of spaces and tabs to a single
      space, because span offsets have to match the client's. That is a real
      constraint, but it silently destroys the indentation of code, a diff
      gutter and any column-aligned text. Declaring `instance_display` uses a
      path that preserves it exactly, so the warning names the condition and
      the fix rather than the transform.
    """
    def _named(ids, limit=5):
        shown = ", ".join(str(i) for i in ids[:limit])
        if len(ids) > limit:
            shown += f", and {len(ids) - limit} more"
        return shown

    if unusable:
        kinds = sorted({kind for _iid, kind in unusable})
        logger.warning(
            "%d item(s) have a '%s' that is not text (%s): %s. They display as "
            "empty or as the bare value; an annotator cannot read what is not "
            "there.",
            len(unusable), text_key, "/".join(kinds),
            _named([iid for iid, _kind in unusable]))

    if whitespace_carrying:
        logger.warning(
            "%d item(s) have a '%s' containing tabs or runs of spaces, and no "
            "`instance_display` is declared: %s. The default rendering path "
            "collapses horizontal whitespace, so indentation and column "
            "alignment are lost. Declare `instance_display` to keep them.",
            len(whitespace_carrying), text_key, _named(whitespace_carrying))


def _load_from_data_sources(config: dict, ism, id_key: str, text_key: str) -> None:
    """
    Load data using the extended DataSourceManager.

    This function initializes the DataSourceManager and loads data from
    configured sources (URLs, cloud storage, databases, etc.).

    Args:
        config: Application configuration
        ism: ItemStateManager instance
        id_key: Key for item IDs
        text_key: Key for text content
    """
    # Import and register source implementations
    from potato.data_sources import init_data_source_manager, get_data_source_manager
    import potato.data_sources.sources  # This registers all source types

    # Initialize the data source manager
    manager = init_data_source_manager(config)

    if not manager:
        logger.warning("DataSourceManager initialization failed")
        return

    # Load initial data from all sources
    total_loaded = manager.load_initial_data()
    logger.info(f"Loaded {total_loaded} items from data sources")

    # Set max annotations per user (unlimited when a dynamic source — e.g. a
    # watched directory or trace ingestion — can add items at runtime; F-037).
    max_annotations_per_user = _default_max_annotations_per_user(config, ism)
    get_user_state_manager().set_max_annotations_per_user(max_annotations_per_user)

    # Render displayed text for all loaded items
    _render_displayed_text(text_key)


def load_user_data(config: dict):

    user_data_dir = config['output_annotation_dir']
    usm = get_user_state_manager()

    if getattr(usm, "use_database", False):
        # Annotators live in the database, not the output directory. Nothing
        # loaded them at boot before, so a restart started with no annotators
        # and the per-item cap counted nobody.
        from potato.database import MysqlUserState
        from potato.server_utils.stored_states import import_file_states_into_mysql
        import_file_states_into_mysql(user_data_dir, usm)
        for user_id in MysqlUserState.stored_user_ids(usm.db_manager):
            try:
                usm.load_user_state_from_db(user_id)
            except Exception as e:
                logger.error("Could not load %s's state from the database: %s", user_id, e)
    else:
        # Check if the output directory exists
        if not os.path.exists(user_data_dir):
            os.makedirs(user_data_dir)
            logger.info("Created output directory: %s" % user_data_dir)
            return

        # For each user's directory, load in their state
        user_dirs = [d for d in os.listdir(user_data_dir) if os.path.isdir(os.path.join(user_data_dir, d))]

        for user_dir in user_dirs:
            if not os.path.isfile(os.path.join(user_data_dir, user_dir,
                                               "user_state.json")):
                # Not an annotator: the training run store (training/) and
                # other tools' folders live here too, and each boot warned
                # about them.
                logger.debug("Skipping %s: no user_state.json", user_dir)
                continue
            try:
                usm.load_user_state(os.path.join(user_data_dir, user_dir))
            except ValueError as e:
                # Skip directories that don't have valid user state files
                logger.warning("Skipping invalid user directory %s: %s" % (user_dir, str(e)))
                continue

    # Rebuild instance_annotators from loaded user state so that
    # adjudication build_queue() (and other code that relies on
    # ism.instance_annotators) works with pre-loaded annotation data.
    ism = get_item_state_manager()
    user_id_to_instance_ids = {}
    for user_id in usm.get_user_ids():
        user_state = usm.get_user_state(user_id)
        if user_state:
            # Every kind of answer makes the user an annotator of the item:
            # an item with only span links or events counted nobody, and the
            # per-item cap was exceeded after a restart.
            # Labels only: timed-out trials do not make the user an annotator
            # of the item (see UserState.get_labeled_instance_ids).
            _labeled = getattr(user_state, "get_labeled_instance_ids",
                               user_state.get_annotated_instance_ids)
            for instance_id in _labeled():
                if ism.has_item(instance_id):
                    ism.register_annotator(instance_id, user_id)
            # Rebuild the per-item assignee index too. It backs the per-item
            # annotator cap alongside instance_annotators, and it is in-memory
            # only -- without this a restart forgets every outstanding hold and
            # the cap goes back to counting submitters, which is the bug it
            # exists to fix.
            assigned = set(user_state.get_assigned_instance_ids())
            for instance_id in assigned:
                if ism.has_item(instance_id):
                    ism.register_assignee(instance_id, user_id)

            # Collect assigned + annotated items so auto-batch cohort pins can be
            # reconstructed below (they are otherwise in-memory only and reset on
            # every restart).
            user_id_to_instance_ids[user_id] = (
                assigned | set(user_state.get_annotated_instance_ids())
            )

    # Restore auto-assigned batch cohort pins from persisted assignments so that
    # returning users stay in their original group and new users keep balancing
    # against accurate per-group counts after a restart. No-op unless
    # batch_assignment.auto_assign_annotators is enabled.
    ism.rebuild_auto_batch_pins_from_users(user_id_to_instance_ids)

    # Recount condition cells so new participants keep balancing after a restart.
    if getattr(usm, "condition_assigner", None) is not None:
        usm.condition_assigner.rebuild_from_users(usm.get_all_users())
    if hasattr(usm, "rebuild_latin_counter"):
        usm.rebuild_latin_counter()

    logger.info("Loaded user data for %d users" % len(usm.get_user_ids()))
    _warn_on_orphaned_schemes(config, usm)


def _warn_on_orphaned_schemes(config: dict, usm) -> None:
    """Warn when saved annotations name a scheme the config no longer defines.

    Editing `annotation_schemes` after people have annotated is silent in every
    direction. An item stays "annotated" whatever it was annotated *with*, so a
    renamed or newly added scheme is never put back in front of anyone who
    already finished, and the three surfaces that report on the study disagree
    without saying so: the overview reports 100% complete, agreement reports
    zero items for every configured scheme, and the CSV export -- which is
    driven by what was stored rather than by the config -- comes out with
    columns named after schemes that no longer exist.

    This does not repair anything. It puts the mismatch in the boot log, which
    is the only place the operator is already looking.
    """
    configured = {s.get("name") for s in (config.get("annotation_schemes") or [])
                  if isinstance(s, dict) and s.get("name")}
    if not configured:
        return

    stored: dict[str, int] = {}
    for user_id in usm.get_user_ids():
        user_state = usm.get_user_state(user_id)
        if not user_state:
            continue
        for labels in user_state.instance_id_to_label_to_value.values():
            for label in labels:
                schema = getattr(label, "schema", None)
                if schema and schema not in configured:
                    stored[schema] = stored.get(schema, 0) + 1

    if not stored:
        return

    named = ", ".join(f"{name} ({count} answer(s))"
                      for name, count in sorted(stored.items()))
    logger.warning(
        "Saved annotations name %d scheme(s) that annotation_schemes no longer "
        "defines: %s. Items already annotated stay annotated, so nobody who "
        "finished will be shown the current schemes, agreement will report zero "
        "items for them, and exports will carry the old names. If this was a "
        "rename, keep the old name or start a new output_annotation_dir.",
        len(stored), named,
    )

#: The practice items, set by load_training_data. Defined here so the name
#: exists before any project loads: it used to appear only once a project
#: with training had loaded, so `from potato.flask_server import
#: training_items` failed or passed depending on what ran first in the
#: process. get_training_instances() skips an empty list, so a server
#: launched as __main__ still finds its items there.
training_items: list = []


def load_training_data(config: dict) -> None:
    """
    Load training data from the training data file specified in the config.

    This function loads training instances with correct answers and explanations
    for the training phase. It validates the training data format and stores
    the training instances for use during the training phase.

    Args:
        config: Configuration dictionary containing training settings

    Side Effects:
        - Stores training instances in global training data storage
        - Validates training data format and consistency
        - Logs loading progress and statistics

    Raises:
        Exception: If training data file is not found or invalid
    """
    # Reset first: a project without training loaded after one with it (in
    # one process, as tests do) kept the earlier project's practice items.
    global training_items
    training_items = []
    if 'training' not in config or not config['training'].get('enabled', False):
        logger.debug("Training not enabled, skipping training data loading")
        return

    training_config = config['training']
    data_file = training_config.get('data_file')

    if not data_file:
        logger.warning("Training enabled but no data_file specified")
        return

    # Resolve the training data file path
    try:
        training_data_path = get_abs_or_rel_path(data_file, config)
    except FileNotFoundError:
        logger.error(f"Training data file not found: {data_file}")
        raise Exception(f"Training data file not found: {data_file}")

    logger.debug(f"Loading training data from {training_data_path}")

    try:
        with open(training_data_path, 'r', encoding='utf-8') as f:
            training_data = json.load(f)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        logger.error(f"Invalid training data file format: {e}")
        raise Exception(f"Invalid training data file format: {e}")

    if not isinstance(training_data, dict):
        raise Exception("Training data must be a JSON object")

    if 'training_instances' not in training_data:
        raise Exception("Training data must contain 'training_instances' field")

    training_instances = training_data['training_instances']
    if not isinstance(training_instances, list):
        raise Exception("training_instances must be a list")

    if not training_instances:
        raise Exception("training_instances cannot be empty")

    # Validate training data against annotation schemes
    annotation_schemes = training_config.get('annotation_schemes', config.get('annotation_schemes', []))

    # Handle both string references and full scheme dictionaries
    scheme_names = set()
    for scheme in annotation_schemes:
        if isinstance(scheme, str):
            # String reference to existing scheme
            scheme_names.add(scheme)
        elif isinstance(scheme, dict) and 'name' in scheme:
            # Full scheme dictionary
            scheme_names.add(scheme['name'])
        else:
            logger.warning(f"Invalid annotation scheme format: {scheme}")

    # Convert training instances to Item objects and store them
    training_items = []

    # A project whose text_key is not "text" -- an image task pointing it at the
    # image URL field, say -- writes its practice question under that key. Accept
    # either, and carry the key through to the Item below.
    training_text_key = config.get("item_properties", {}).get("text_key", "text")

    # Which key on a training instance names its categories. Three spellings
    # reach here from reasonable authors, and only the first used to work:
    #
    #   category    the historic singular, and the only one that worked
    #   categories  the plural -- the same word the READER uses
    #               (`get_training_instance_categories`), and it was worse
    #               than ignored: `item_data = dict(instance)` copied the
    #               author's value and the `update()` below then overwrote
    #               it with the empty list normalized from the absent
    #               singular
    #   <category_key>  whatever `item_properties.category_key` is set to --
    #               the one category spelling the author has already
    #               committed to, because it is how the corpus is tagged
    #
    # Two of the three passed training and qualified the annotator for
    # nothing, which lands them on the no-work page telling them to add
    # categorized training questions -- which is what they did.
    corpus_category_key = config.get(
        "item_properties", {}).get("category_key")
    training_category_keys = ["category", "categories"]
    if corpus_category_key and corpus_category_key not in training_category_keys:
        training_category_keys.append(corpus_category_key)

    instances_with_categories = 0

    for instance in training_instances:
        # Validate required fields
        if 'id' not in instance or 'correct_answers' not in instance:
            raise Exception(f"Training instance missing required fields: {instance}")
        if 'text' not in instance and training_text_key not in instance:
            raise Exception(
                f"Training instance {instance['id']} has neither 'text' nor the "
                f"configured text_key '{training_text_key}'"
            )

        # Validate correct_answers correspond to annotation schemes. Span
        # answers given as words are turned into offsets here, once, against
        # the question's text.
        question_text = instance.get(training_text_key) or instance.get('text', '')
        graded_answers = {}
        for scheme_name, answer in instance['correct_answers'].items():
            if scheme_name not in scheme_names:
                logger.warning(f"Training instance {instance['id']} contains unknown scheme: {scheme_name}")
            from potato.server_utils.config_module import training_gold
            graded, problem = training_gold(config.get("annotation_schemes"),
                                            scheme_name, answer, question_text)
            graded_answers[scheme_name] = graded if problem is None else answer
            if problem:
                # No trainee could ever answer it right.
                from potato.server_utils.config_module import ConfigValidationError
                raise ConfigValidationError(
                    f"Training instance {instance['id']}: {problem}")

        # Normalize the category field (string or list), from whichever of
        # the accepted keys this author used.
        categories = []
        for category_key in training_category_keys:
            category_value = instance.get(category_key)
            if category_value is None:
                continue
            if isinstance(category_value, str):
                categories = [category_value] if category_value.strip() else []
            elif isinstance(category_value, list):
                categories = [c for c in category_value
                              if isinstance(c, str) and c.strip()]
            else:
                logger.warning(
                    f"Training instance {instance['id']} has invalid "
                    f"'{category_key}' type: {type(category_value)}")
                categories = []
            if categories:
                break
        if categories:
            instances_with_categories += 1

        # Create Item object for training instance.
        #
        # Start from the instance itself rather than a fixed six keys. The old
        # version copied id/text/correct_answers/explanation/displayed_text and
        # threw the rest away, so an image project's `image_url` -- the field its
        # text_key names, and the one the practice page needs -- never reached
        # the Item. The page then fell back to the prose in `text` and asked the
        # browser to load a sentence as an image.
        question_text = instance.get(training_text_key) or instance.get('text', '')
        item_data = dict(instance)
        item_data.update({
            'id': instance['id'],
            'correct_answers': graded_answers,
            'explanation': instance.get('explanation', ''),
            'displayed_text': get_displayed_text(question_text),
            'categories': categories  # Store normalized categories list
        })

        training_item = Item(instance['id'], item_data)
        training_items.append(training_item)

    # min_correct above the number of questions fails every annotator, and
    # nothing said so: the study ran and screened out everyone.
    criteria = training_config.get('passing_criteria') or {}
    n_questions = len(training_items)
    min_correct = criteria.get('min_correct')
    if isinstance(min_correct, int) and min_correct > n_questions:
        from potato.server_utils.config_module import ConfigValidationError
        raise ConfigValidationError(
            f"training.passing_criteria.min_correct is {min_correct}, but the training "
            f"data has {n_questions} question(s), so no annotator can pass")
    # The passing rule changed in 2.16.0 (first attempts only), and a study
    # that never set min_correct is now the strictest screen there is. Say so.
    first_try = not TrainingState.counts_retries(config)
    if criteria.get('require_all_correct') or min_correct is None:
        needed = f"all {n_questions}"
    else:
        needed = f"{min_correct} of {n_questions}"
    logger.info("Training: passing needs %s question(s) answered correctly%s%s",
                needed, " on the first try" if first_try else ", retries counted",
                " (min_correct not set, so every question)"
                if min_correct is None and not criteria.get('require_all_correct') else "")

    # Category-based assignment qualifies an annotator ONLY from their
    # per-category training scores, so training questions that carry no
    # category qualify nobody -- the annotator passes training and is then
    # served nothing. Silent until now, and invisible from the config
    # alone, because the training block exists and looks complete.
    cat_config = config.get("category_assignment")
    dynamic_config = (cat_config or {}).get("dynamic")
    dynamic_on = (isinstance(dynamic_config, dict)
                  and bool(dynamic_config.get("enabled")))
    if (str(config.get("assignment_strategy") or "").lower()
            in ("category_based", "category-based")
            and not dynamic_on
            and instances_with_categories == 0):
        logger.warning(
            "assignment_strategy is category_based, but none of the %d "
            "training question(s) carries a category, so no annotator can "
            "qualify for one and every one of them will be served nothing. "
            "Tag each training question with %s.",
            len(training_items),
            " or ".join(repr(k) for k in training_category_keys),
        )

    logger.info(f"Loaded {len(training_items)} training instances")
    logger.debug(f"Training instances: {[item.get_id() for item in training_items]}")


def get_training_instances() -> List[Item]:
    """
    Get the loaded training instances.

    Returns:
        List of training Item objects
    """
    global training_items
    # Bridge the __main__ vs potato.flask_server module split. When the server is
    # launched from source via `python potato/flask_server.py start ...`, this file
    # executes in the `__main__` namespace, so load_training_data's
    # `global training_items` binds `__main__.training_items`. But routes.py and
    # user_state_management.py call this function via
    # `from potato.flask_server import get_training_instances`, which is the
    # *potato.flask_server* copy whose own global is never set — previously
    # leaving the training phase with "No training instance available". Scan the
    # candidate module namespaces so the data is found regardless of launch style.
    for _mod_name in (__name__, 'potato.flask_server', '__main__'):
        _mod = sys.modules.get(_mod_name)
        _items = getattr(_mod, 'training_items', None) if _mod is not None else None
        if _items:
            return _items
    return training_items if 'training_items' in globals() else []


def get_training_correct_answers(instance_id: str) -> Dict[str, Any]:
    """
    Get the correct answers for a training instance.

    Args:
        instance_id: The ID of the training instance

    Returns:
        Dictionary of correct answers for the instance
    """
    training_items = get_training_instances()
    for item in training_items:
        if item.get_id() == instance_id:
            return item.get_data().get('correct_answers', {})
    return {}


def get_training_explanation(instance_id: str) -> str:
    """
    Get the explanation for a training instance.

    Args:
        instance_id: The ID of the training instance

    Returns:
        Explanation string for the instance
    """
    training_items = get_training_instances()
    for item in training_items:
        if item.get_id() == instance_id:
            return item.get_data().get('explanation', '')
    return ''


def get_training_instance_categories(instance_id: str) -> List[str]:
    """
    Get the categories for a training instance.

    Args:
        instance_id: The ID of the training instance

    Returns:
        List of category names (empty list if no categories)
    """
    training_items = get_training_instances()
    for item in training_items:
        if item.get_id() == instance_id:
            return item.get_data().get('categories', [])
    return []


# =============================================================================
# Prolific Integration Functions
# =============================================================================

def init_prolific_study(config: dict) -> None:
    """
    Initialize the Prolific study instance from config.

    This function reads the Prolific configuration and initializes the
    ProlificStudy API wrapper for tracking participants and managing
    study status.

    Args:
        config: The application configuration dictionary

    Side Effects:
        - Sets global PROLIFIC_STUDY_INSTANCE
        - May start workload checker thread
    """
    global PROLIFIC_STUDY_INSTANCE

    prolific_config = config.get('prolific', {})
    if not prolific_config:
        logger.debug("No Prolific configuration found")
        return

    # Check for config file path
    config_file_path = prolific_config.get('config_file_path')
    if config_file_path:
        # Load Prolific config from file
        import yaml
        prolific_config_path = get_abs_or_rel_path(config_file_path, config)
        if os.path.exists(prolific_config_path):
            with open(prolific_config_path, 'r', encoding='utf-8') as f:
                prolific_settings = yaml.safe_load(f)
                logger.info(f"Loaded Prolific config from {prolific_config_path}")
        else:
            logger.warning(f"Prolific config file not found: {prolific_config_path}")
            return
    else:
        # Use inline config
        prolific_settings = prolific_config

    # Validate required fields
    token = prolific_settings.get('token')
    study_id = prolific_settings.get('study_id')

    if not token or not study_id:
        logger.warning("Prolific config missing 'token' or 'study_id'")
        return

    # Get optional settings
    max_concurrent_sessions = prolific_settings.get('max_concurrent_sessions', 30)
    workload_checker_period = prolific_settings.get('workload_checker_period', 60)

    # Get saving directory for submission data
    saving_dir = config.get('output_annotation_dir', 'annotation_output')

    try:
        PROLIFIC_STUDY_INSTANCE = ProlificStudy(
            token=token,
            study_id=study_id,
            saving_dir=saving_dir,
            max_concurrent_sessions=max_concurrent_sessions,
            workload_checker_period=workload_checker_period
        )
        logger.info(f"Initialized Prolific study: {study_id}")
        logger.info(f"Study info: {PROLIFIC_STUDY_INSTANCE.get_basic_study_info()}")

        # Auto pause/resume polling is opt-in: it makes recurring Prolific API
        # calls, so existing token-configured deployments must not start polling
        # just because they upgraded.
        if prolific_settings.get('workload_checker', False):
            # With webhooks delivering submission changes in real time, the
            # poller only reconciles missed events — slow it down.
            webhooks_enabled = (((config.get('crowdsourcing') or {}).get('prolific') or {})
                                .get('webhooks') or {}).get('enabled', False)
            if webhooks_enabled:
                PROLIFIC_STUDY_INSTANCE.checker_period = max(
                    PROLIFIC_STUDY_INSTANCE.checker_period, 600)
            PROLIFIC_STUDY_INSTANCE.start_workload_monitor()
            import atexit

            def cleanup_prolific_monitor():
                study = get_prolific_study()
                if study:
                    study.stop_workload_monitor()
            atexit.register(cleanup_prolific_monitor)

    except Exception as e:
        logger.error(f"Failed to initialize Prolific study: {e}")
        PROLIFIC_STUDY_INSTANCE = None


def get_prolific_study() -> 'ProlificStudy':
    """
    Get the global Prolific study instance.

    Returns:
        ProlificStudy instance if configured, None otherwise
    """
    global PROLIFIC_STUDY_INSTANCE
    # Same __main__ vs potato.flask_server split as get_training_instances (F-044):
    # init_prolific_study reassigns this global, so under `python flask_server.py`
    # it lands on __main__ while routes.py reads the potato.flask_server copy (None).
    # Scan candidate namespaces so a configured study is found regardless of launch.
    for _mod_name in (__name__, 'potato.flask_server', '__main__'):
        _mod = sys.modules.get(_mod_name)
        _inst = getattr(_mod, 'PROLIFIC_STUDY_INSTANCE', None) if _mod is not None else None
        if _inst is not None:
            return _inst
    return PROLIFIC_STUDY_INSTANCE


def _prefill_diversity_embeddings(dm, config: dict) -> None:
    """
    Prefill embeddings for diversity ordering with progress bar.

    Args:
        dm: DiversityManager instance
        config: Application configuration
    """
    from tqdm import tqdm
    from potato.embedders import resolve

    ism = get_item_state_manager()
    items = list(ism.items())[:dm.config.prefill_count]
    if not items:
        return

    # Which field, and which encoder? Asking the project rather than assuming
    # text: `item.get_text()` falls back to an item's first string value, so a
    # vision corpus used to embed its own instance ids and say nothing about it.
    samples = [item.get_data() for item in items[:50]]
    embedder = resolve(config, samples=samples,
                       cache_dir=config.get("output_annotation_dir"))
    if not embedder.available:
        logger.warning("Diversity embeddings unavailable: %s",
                       embedder.spec.unavailable_reason)
        print(f"Skipping embeddings: {embedder.spec.unavailable_reason}")
        return
    dm.use_embedder(embedder)

    texts = {}
    for item in items:
        reference = embedder.reference_for(item.get_data())
        if reference is not None:
            texts[item.get_id()] = reference

    if not texts:
        logger.warning(
            "Diversity embeddings: no item carried the field '%s'",
            embedder.spec.source_field)
        return

    print(f"Prefilling {len(texts)} embeddings "
          f"({embedder.spec.backend}/{embedder.spec.model} "
          f"over '{embedder.spec.source_field}')...")

    # Track progress with tqdm
    completed = [0]

    def on_complete(iid, emb):
        completed[0] += 1

    with tqdm(total=len(texts), desc="Computing embeddings", unit="item") as pbar:
        # Compute in batches
        batch_size = dm.config.batch_size
        ids = list(texts.keys())

        for i in range(0, len(ids), batch_size):
            batch_ids = ids[i:i + batch_size]
            batch_texts = {iid: texts[iid] for iid in batch_ids}
            dm.compute_embeddings_batch(batch_texts, callback=on_complete)
            pbar.update(len(batch_ids))

    # Run clustering after prefill
    if dm.cluster_items():
        stats = dm.get_stats()
        logger.info(
            f"Clustered {stats['embedding_count']} items into "
            f"{stats['cluster_count']} clusters"
        )


def apply_cot_segmentation_to_all(config: dict) -> None:
    """Segment long CoT reasoning on every loaded item, per the ``cot_segmentation``
    config block. No-op when the block is absent. The ``llm`` strategy reuses the
    configured AI/judge endpoint; any endpoint error falls back to heuristics.
    """
    seg_config = config.get("cot_segmentation")
    if not seg_config or not isinstance(seg_config, dict):
        return

    from potato.server_utils.cot_segmentation import apply_cot_segmentation

    endpoint = None
    if seg_config.get("strategy") == "llm":
        try:
            from potato.ai.ai_endpoint import AIEndpointFactory
            endpoint = AIEndpointFactory.create_endpoint(config)
        except Exception as exc:  # noqa: BLE001 - heuristic fallback on any error
            logger.warning("cot_segmentation 'llm' endpoint unavailable, using heuristics: %s", exc)

    count = 0
    for item in get_item_state_manager().items():
        data = item.get_data()
        if isinstance(data, dict):
            before = data.get(seg_config.get("target_key", "cot_steps"))
            apply_cot_segmentation(data, seg_config, endpoint=endpoint)
            if data.get(seg_config.get("target_key", "cot_steps")) is not before:
                count += 1
    logger.info("CoT segmentation applied to %d items (strategy=%s)",
                count, seg_config.get("strategy", "auto"))


def _init_automation_manager_early(config: dict) -> None:
    """Build the automation manager BEFORE the corpus loads.

    `ItemStateManager.add_item` calls `automation.process_item` for every item,
    static or ingested -- but the manager was built during blueprint
    registration, which happens after `load_all_data`. So
    `get_automation_manager()` returned None for every item in a file-loaded
    corpus, `items_processed` stayed 0, and `automation` only ever saw traffic
    that arrived after boot. The triage scorer beside it initializes earlier
    and did run, which is why one of the pair worked and the other did not.

    `configure_app` still calls `init_automation_manager` and no-ops when this
    has already run, so the WSGI path keeps working unchanged.
    """
    if not (config.get("automation") or {}).get("enabled", False):
        return
    try:
        from potato.automation import (get_automation_manager,
                                       init_automation_manager)
        if get_automation_manager() is None:
            init_automation_manager(config)
    except Exception as e:
        logger.warning("Could not initialize the automation rules engine "
                       "before loading data: %s", e)


def _restore_backup_before_state_loads(config: dict) -> None:
    """Bring backed-up data back into an empty task, on both startup paths.

    Before the authenticator, which reads the registered accounts from
    user_config.json at init, and before load_all_data, which reads every
    user_state.json. On a host whose disk did not survive the restart this is
    the only way the annotations collected so far come back. A no-op unless a
    backup is configured and no annotator state exists locally.
    """
    from potato.server_utils.backup import restore_on_boot
    restore_on_boot(config)


def _restore_ibws_rounds(config: dict) -> None:
    """Bring the IBWS manager back to the round the study had reached.

    Rounds live in memory and every boot starts again at round 1. Tuples are
    generated deterministically from the seed and the stored answers, so the
    rounds are replayed: while the current round is fully annotated, score it
    and generate the next. The tuples themselves are already back (they are
    journalled as runtime items), so only the manager's state is rebuilt.
    """
    from potato.ibws_manager import get_ibws_manager
    mgr = get_ibws_manager()
    if mgr is None:
        return
    bws_schema = next((s.get("name") for s in config.get("annotation_schemes", [])
                       if isinstance(s, dict) and s.get("annotation_type") == "bws"), None)
    if not bws_schema:
        return
    ism, usm = get_item_state_manager(), get_user_state_manager()
    id_key = config["item_properties"]["id_key"]
    replayed = 0
    while not mgr.is_completed() and mgr.check_round_complete(ism, bws_schema):
        new_tuples = mgr.advance_round(ism, usm, bws_schema)
        if not new_tuples:
            break
        replayed += 1
        for t in new_tuples:
            if not ism.has_item(str(t[id_key])):
                ism.add_item(str(t[id_key]), t)
    if replayed:
        _render_displayed_text(config["item_properties"]["text_key"])
        logger.info("IBWS: restored to round %d", mgr.current_round)


def load_all_data(config: dict):
    '''Loads instance and annotation data from the files specified in the config.'''
    load_annotation_schematic_data(config)
    load_instance_data(config)
    # Items added while an earlier run was up (trace webhook, MCP add_items).
    # Before annotator state loads, or its queue is pruned of them.
    from potato.server_utils.runtime_items import load_runtime_items
    if load_runtime_items(config, get_item_state_manager()):
        _render_displayed_text(config["item_properties"]["text_key"])
    # Segment long chain-of-thought reasoning into per-step lists (feeds the
    # cot_trace display + process_reward schema). Must run after items load so
    # every static item is segmented before assignment/rendering.
    apply_cot_segmentation_to_all(config)
    # A listening test item that would lose its reference or slots.
    from potato.listening.checks import check_items as _check_listening_items
    _check_listening_items(config, get_item_state_manager())
    # A math_input answer_field no item has (warned, not refused).
    from potato.server_utils.schemas.math_input import check_items as _check_math_items
    _check_math_items(config, get_item_state_manager())
    from potato.server_utils.schemas.graph_annotation import check_items as _check_graph_items
    _check_graph_items(config, get_item_state_manager())
    from potato.server_utils.schemas.sequence_alignment import check_items as _check_msa_items
    _check_msa_items(config, get_item_state_manager())
    from potato.server_utils.schemas.music_score import check_items as _check_score_items
    _check_score_items(config, get_item_state_manager())
    from potato.server_utils.schemas.web_replay import check_items as _check_replay_items
    _check_replay_items(config, get_item_state_manager())
    from potato.server_utils.schemas.phylo_tree import check_items as _check_phylo_items
    _check_phylo_items(config, get_item_state_manager())
    # Replay model predictions from previous training runs back into item data.
    # They are not durable on their own: item_data["predictions"] is populated
    # from the input file at load time and nothing re-persists it, so without
    # this every prelabel written at runtime vanishes on restart and the review
    # queue empties itself each time the server bounces. After the items load:
    # it ran from load_annotation_schematic_data, before any item existed, so
    # the first prediction raised KeyError and nothing was ever restored.
    if config.get("model_training", {}).get("enabled", False):
        try:
            from potato.training.writeback import rehydrate_predictions
            restored = rehydrate_predictions(config, get_item_state_manager())
            if restored:
                logger.info("Restored %d model prediction(s) from earlier "
                            "training runs", restored)
        except Exception as e:
            logger.warning("Could not restore model predictions: %s", e)
    # Stamp per-item annotator caps for the overlap sample (must run before
    # user_data so that initial assignments see the heterogeneous caps).
    try:
        from potato.server_utils.overlap_sampler import apply_overlap_sample
        sampled = apply_overlap_sample(get_item_state_manager(), config)
        if sampled:
            logger.info("Overlap sampling stamped %d items", len(sampled))
    except Exception as exc:
        logger.warning("Overlap sampling skipped due to error: %s", exc)
    load_user_data(config)
    _restore_ibws_rounds(config)
    if config.get("active_pairs"):
        from potato import active_pairs
        manager = active_pairs.get_manager()
        if manager is not None:
            reached = manager.restore(item.get_data() for item in get_item_state_manager().items())
            logger.info("active_pairs: restored to round %d", reached)
    load_phase_data(config)
    # Declared machine raters whose answers come from a file. After the phase
    # pages load, so each rater's state is put on the annotation page; the
    # loader writes the item side itself, so the rebuild above is not needed.
    from potato.machine_raters import load_declared_predictions, load_human_annotations
    load_declared_predictions(config)
    # People's codes from outside Potato, after the machine raters, which
    # their loader refuses to overwrite.
    load_human_annotations(config)
    load_highlights_data(config)
    load_training_data(config)
    init_prolific_study(config)
    init_mturk_hit(config)
    from potato.crowdsourcing import init_crowd_provider
    init_crowd_provider(config)

    logger.debug(f"STATES: {get_user_state_manager().phase_type_to_name_to_page}")

def load_annotation_schematic_data(config: dict) -> None:
    # Lazy import - only when this function is called
    from server_utils.front_end import generate_annotation_html_template

    # No longer need to swap in template paths - they are hardcoded in front_end.py

    task_dir = config["task_dir"]
    # Swap in the right file paths if the user specified the default templates
    if config["site_dir"] == "default" or True:
        templates_dir = os.path.join(cur_program_dir, 'templates')
        if not os.path.exists(templates_dir):
            # make the directory
            os.makedirs(templates_dir)
        config["site_dir"] = templates_dir

    # Creates the templates we'll use in flask by mashing annotation
    # specification on top of the proto-templates
    html_template_fname = generate_annotation_html_template(config)

    # Register that we have an annotation phase. Theoretically, we always
    # should have this, but perhaps there will be some future case where
    # annotation is not the primary task.
    #
    # NOTE: We don't have any HTML for this yet...
    usm = get_user_state_manager()
    usm.add_phase(UserPhase.ANNOTATION, config['annotation_task_name'],
                  html_template_fname)



def load_highlights_data(config: dict) -> None:
    """
    Load keyword highlights from a TSV file specified in the config.

    The TSV file should have columns: Word, Label, Schema
    - Word: The keyword or phrase to highlight (supports * wildcards)
    - Label: The annotation label associated with this keyword
    - Schema: The annotation schema name

    Wildcards are converted to regex patterns:
    - 'word*' matches 'word', 'words', 'wording', etc.
    - '*word' matches 'sword', 'keyword', etc.
    - 'word' matches exactly 'word' (case-insensitive, word boundaries)

    Also loads keyword_highlight_settings from config:
    - keyword_probability: Probability of showing matched keywords (default: 1.0)
    - random_word_probability: Probability of highlighting random words (default: 0.0)
    - random_word_label: Label for random highlights (default: 'distractor')
    - random_word_schema: Schema for random highlights (default: 'keyword')
    """
    # IMPORTANT: When running as __main__, we need to modify the list in the
    # package module (potato.flask_server) so that routes.py can see the changes.
    # This is because Python treats __main__ and potato.flask_server as different modules.
    import sys
    if __name__ == '__main__' and 'potato.flask_server' in sys.modules:
        # Use the package module's list instead of __main__'s list
        pkg_module = sys.modules['potato.flask_server']
        patterns_list = pkg_module.keyword_highlight_patterns
        emphasis_map = pkg_module.emphasis_corpus_to_schemas
        settings_dict = pkg_module.keyword_highlight_settings
    else:
        global keyword_highlight_patterns, emphasis_corpus_to_schemas, keyword_highlight_settings
        patterns_list = keyword_highlight_patterns
        emphasis_map = emphasis_corpus_to_schemas
        settings_dict = keyword_highlight_settings

    # Load keyword highlight settings from config (with defaults)
    config_settings = config.get('keyword_highlight_settings', {})
    settings_dict['keyword_probability'] = config_settings.get('keyword_probability', 1.0)
    settings_dict['random_word_probability'] = config_settings.get('random_word_probability', 0.0)
    settings_dict['random_word_label'] = config_settings.get('random_word_label', 'distractor')
    settings_dict['random_word_schema'] = config_settings.get('random_word_schema', 'keyword')
    logger.debug(f"Loaded keyword highlight settings: {settings_dict}")

    keyword_highlights_file = config.get("keyword_highlights_file")
    if not keyword_highlights_file:
        logger.debug("No keyword_highlights_file specified in config")
        return

    # Note: CWD is already set to task_dir by config_module.py,
    # so we just need to convert to absolute path from CWD
    # (don't prepend task_dir again, or we'll double the path)
    keyword_highlights_file = os.path.realpath(keyword_highlights_file)

    if not os.path.exists(keyword_highlights_file):
        logger.warning(f"Keyword highlights file not found: {keyword_highlights_file}")
        return

    logger.info(f"Loading keyword highlights from: {keyword_highlights_file}")

    # Clear the existing list in place (don't reassign) so that modules
    # that imported keyword_highlight_patterns see the updated contents
    patterns_list.clear()

    try:
        with open(keyword_highlights_file, 'r', encoding='utf-8') as f:
            raw = f.read()
    except OSError as e:
        logger.error(f"Error reading keyword highlights file: {e}")
        return

    try:
        entries, detected_format = _parse_keyword_highlight_entries(
            raw, keyword_highlights_file)
    except Exception as e:  # noqa: BLE001 - a bad file must not stop the boot
        logger.error(f"Error loading keyword highlights file: {e}")
        patterns_list.clear()
        return

    for entry in entries:
        word = entry["word"]
        label, schema, color = entry["label"], entry["schema"], entry["color"]

        # Convert wildcard pattern to regex.
        # Escape special regex characters except *.
        # A wildcard matches word characters of any script, marks included.
        from potato.server_utils.unicode_names import word_class, word_edges
        escaped = re.escape(word).replace(r'\*', f'[{word_class()}]*')

        # Whole words, except where the author asked for a wildcard edge.
        # Not \b: it falls before a Hindi vowel sign, so "किला" never
        # matched, and Chinese has no spaces, so "猫" never matched in a
        # sentence. word_edges guards only edges in spaced scripts.
        before, after = word_edges(word.strip('*'))
        pattern = escaped if word.startswith('*') else before + escaped
        if not word.endswith('*'):
            pattern = pattern + after

        try:
            compiled_regex = re.compile(pattern, re.IGNORECASE)
        except re.error as e:
            logger.warning(f"Invalid regex pattern for keyword '{word}': {e}")
            continue

        patterns_list.append({
            'pattern': word,
            'regex': compiled_regex,
            'label': label,
            'schema': schema,
        })
        # Also populate the emphasis corpus for backward compatibility
        emphasis_map[word].add(HighlightSchema(label=label, schema=schema))

        # A per-keyword colour goes into the same registry the span schemas
        # use, which is where /keyword_highlights reads it back from.
        if color:
            from potato.server_utils.schemas.span import set_span_color
            set_span_color(schema, label, _as_rgb_triple(color, word))

    if patterns_list:
        logger.info("Loaded %d keyword highlight patterns from %s (read as %s)",
                    len(patterns_list), keyword_highlights_file, detected_format)
    else:
        logger.warning(
            "Loaded 0 keyword highlight patterns from %s (read as %s). "
            "Accepted formats: a CSV or TSV with a 'keyword' header column "
            "(plus optional label, schema, color), one keyword per line, or "
            "JSON/JSONL/YAML holding a list of keywords, a list of objects, "
            "or a {keyword: label} mapping. See "
            "docs/administration/productivity.md",
            keyword_highlights_file, detected_format)


def _as_rgb_triple(color, context=""):
    """Normalise a keyword colour to the ``(r, g, b)`` string the registry stores.

    Delegates to the span registry's own parser, which is the thing that
    decides what a stored colour may look like. This used to be a second
    implementation that read hex and passed everything else through
    unchanged -- so a keyword colour written ``rgb(0, 128, 255)`` was stored
    raw and the chip rendered ``rgbrgb(0, 128, 255)``, the exact failure the
    hex branch existed to prevent.
    """
    from potato.server_utils.schemas.span import to_rgb_triple
    return to_rgb_triple(color, f"keyword {context!r}" if context else "")


#: Column names accepted for each field of a keyword-highlights table, matched
#: case-insensitively with spaces/underscores/hyphens ignored. The names people
#: actually write differ from the ones the original TSV used, and a header the
#: reader does not recognise costs the study its highlights silently.
KEYWORD_HIGHLIGHT_COLUMNS = {
    "word": ("keyword", "word", "pattern", "term", "text", "phrase"),
    "label": ("label", "category", "class", "tag", "name"),
    "schema": ("schema", "scheme", "annotationscheme", "annotationschema"),
    "color": ("color", "colour", "highlightcolor", "highlightcolour"),
}


def _normalize_keyword_column(name):
    return "".join(ch for ch in str(name or "").lower()
                   if ch.isalnum())


def _keyword_column_map(header_cells):
    """Map a header row's cells onto (word, label, schema, color) positions."""
    mapping = {}
    for index, cell in enumerate(header_cells):
        normalized = _normalize_keyword_column(cell)
        for field, aliases in KEYWORD_HIGHLIGHT_COLUMNS.items():
            if normalized in aliases and field not in mapping:
                mapping[field] = index
    return mapping


def _keyword_entry(word, label="", schema="", color=""):
    word = str(word or "").strip()
    if not word:
        return None
    return {
        "word": word,
        "label": str(label or "").strip(),
        "schema": str(schema or "").strip(),
        "color": str(color or "").strip(),
    }


def _keyword_entries_from_object(row):
    """One entry from a mapping, whatever the keys are called."""
    resolved = {}
    for key, value in row.items():
        normalized = _normalize_keyword_column(key)
        for field, aliases in KEYWORD_HIGHLIGHT_COLUMNS.items():
            if normalized in aliases and field not in resolved:
                resolved[field] = value
    return _keyword_entry(resolved.get("word"), resolved.get("label"),
                          resolved.get("schema"), resolved.get("color"))


#: A leading ``#`` starts a comment, EXCEPT when what follows is a hex colour.
#: ``#ffcc00,latch,Defect`` is a data row whose first cell is a colour, and
#: dropping it as a comment deleted the keyword and reported "Loaded 0" --
#: which reads as an empty file rather than an unreadable one. Hex is the
#: natural way to write a colour and `color` first is an ordinary spreadsheet
#: layout, so this is not an exotic file.
_HEX_COLOUR_CELL = re.compile(r"^#(?:[0-9a-fA-F]{3,8})(?:\s*[,;\t|]|\s*$)")


def _is_keyword_comment_line(line):
    """Whether ``line`` is a comment rather than a data row.

    A comment is a ``#`` followed by something that is not a colour. Ambiguity
    only arises for a bare ``#abc``-style line with no delimiter after it,
    which is read as a colour -- a comment whose entire text is three to eight
    hex letters and nothing else.
    """
    stripped = line.lstrip()
    if not stripped.startswith("#"):
        return False
    return not _HEX_COLOUR_CELL.match(stripped)


def _parse_keyword_highlight_entries(raw, path):
    """Parse a keyword-highlights file into entry dicts.

    Every documented shape is header-first, and headers are matched by name
    rather than by position, so the columns can be in any order and can be
    called any of several sensible things -- ``keyword``/``word``/``pattern``
    for the term, ``label``/``category``/``tag`` for what to call it. See
    ``docs/administration/productivity.md``.

    Accepted:

        keyword,label,schema         CSV or TSV with a header row
        keyword                      a single-column file, header optional
        [{"keyword": ..., ...}]      JSON array of objects, or of strings
        {"latch": "Hazard"}          JSON object mapping keyword to label
        {"keyword": ...}             JSONL, one object per line
        (the same shapes in YAML)

    Before this read more than one of them, three of the four obvious things
    to write loaded zero patterns and logged "Loaded 0", which reads as an
    empty file rather than an unrecognised one. Nothing downstream fails when
    highlighting is missing, so a study just ran without the highlights its
    author configured.

    Returns a list of ``{word, label, schema, color}`` dicts; ``label``,
    ``schema`` and ``color`` are "" where the file does not carry them.
    """
    import csv
    import json

    text = (raw or "").strip()
    if not text:
        return [], "empty"

    extension = os.path.splitext(path or "")[1].lower()
    content_lines = [line for line in text.splitlines()
                     if line.strip() and not _is_keyword_comment_line(line)]
    # JSONL first when it looks like JSONL, so the whole-file JSON parse does
    # not fail on it and log a misleading "does not parse".
    looks_like_jsonl = (
        len(content_lines) > 1
        and all(line.lstrip().startswith("{") for line in content_lines)
    )

    if not looks_like_jsonl and (text[0] in "[{" or extension == ".json"):
        entries, fmt = _parse_keyword_json(text, path)
        if entries is not None:
            return entries, fmt

    if extension in (".yaml", ".yml"):
        try:
            import yaml as _yaml
            data = _yaml.safe_load(text)
        except Exception as e:  # noqa: BLE001 - fall through to delimited text
            logger.warning("%s did not parse as YAML (%s); reading it as "
                           "delimited text instead", path, e)
        else:
            entries = _keyword_entries_from_data(data, path)
            if entries is not None:
                return entries, "yaml"

    lines = content_lines
    if not lines:
        return [], "empty"

    # JSONL: every line its own JSON object.
    if lines and all(line.lstrip().startswith("{") for line in lines):
        entries = []
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                entries = None
                break
            entry = _keyword_entries_from_object(row) if isinstance(row, dict) else None
            if entry:
                entries.append(entry)
        if entries is not None:
            return entries, "jsonl"

    delimiter = "\t" if "\t" in lines[0] else ("," if "," in lines[0] else None)
    if delimiter is None:
        # Single column. A lone "keyword" header line would otherwise become a
        # keyword in its own right.
        if _normalize_keyword_column(lines[0]) in KEYWORD_HIGHLIGHT_COLUMNS["word"]:
            lines = lines[1:]
        entries = [_keyword_entry(line) for line in lines]
        return [e for e in entries if e], "one keyword per line"

    header_cells = next(csv.reader([lines[0]], delimiter=delimiter))
    columns = _keyword_column_map(header_cells)
    if "word" in columns:
        entries = []
        for number, row in enumerate(csv.reader(lines[1:], delimiter=delimiter),
                                     start=2):
            if len(row) != len(header_cells):
                # Almost always an unquoted value containing the delimiter --
                # `rgb(255,0,0)` is three cells to a CSV reader. The values
                # then slide along the header and the keyword column picks up
                # a fragment of the colour, so the row is dropped rather than
                # stored as nonsense. Naming the line is the whole point: the
                # author cannot see this from "Loaded 3 patterns".
                logger.warning(
                    "%s line %d has %d fields but the header declares %d, so "
                    "the row was skipped. A value containing a %s must be "
                    "quoted: \"rgb(255,0,0)\".",
                    path, number, len(row), len(header_cells),
                    "tab" if delimiter == "\t" else "comma")
                continue

            def cell(field):
                index = columns.get(field)
                return row[index] if index is not None and index < len(row) else ""
            entry = _keyword_entry(cell("word"), cell("label"),
                                   cell("schema"), cell("color"))
            if entry:
                entries.append(entry)
        return entries, f"delimited with a header ({', '.join(header_cells)})"

    # No recognisable header. Read positionally and say so: a file whose first
    # column is not the keyword will produce nonsense, and the log line is the
    # only place that becomes visible.
    logger.warning(
        "%s has no recognised header row, so its columns are being read "
        "positionally as keyword, label, schema. Add a header line -- "
        "'keyword,label,schema' -- to be explicit.", path)
    entries = []
    for row in csv.reader(lines, delimiter=delimiter):
        entry = _keyword_entry(*(list(row) + ["", "", ""])[:4])
        if entry:
            entries.append(entry)
    return entries, "delimited, no header"


def _parse_keyword_json(text, path):
    """(entries, format) from JSON text, or (None, None) if it is not JSON."""
    import json
    try:
        data = json.loads(text)
    except ValueError:
        logger.warning("%s starts like JSON but does not parse; reading it "
                       "as delimited text instead", path)
        return None, None
    entries = _keyword_entries_from_data(data, path)
    if entries is None:
        return [], "json"
    return entries, "json"


def _keyword_entries_from_data(data, path):
    """Entries from already-parsed JSON/YAML, or None if the shape is wrong."""
    if isinstance(data, dict):
        # {"latch": "Hazard"} -- keyword to label.
        entries = []
        for key, value in data.items():
            if isinstance(value, dict):
                entry = _keyword_entries_from_object(dict(value, keyword=key))
            else:
                entry = _keyword_entry(key, value)
            if entry:
                entries.append(entry)
        return entries
    if isinstance(data, list):
        entries = []
        for row in data:
            if isinstance(row, str):
                entry = _keyword_entry(row)
            elif isinstance(row, dict):
                entry = _keyword_entries_from_object(row)
            else:
                entry = None
            if entry:
                entries.append(entry)
        return entries
    logger.warning("%s parsed to %s; expected a list or an object",
                   path, type(data).__name__)
    return None


def _check_phase_schemes(schemes, source, phase_name):
    """See potato/server_utils/phase_files.py; `potato validate` runs the same check."""
    from potato.server_utils.phase_files import check_phase_schemes
    check_phase_schemes(schemes, source, phase_name, config.get("plugins") or [])


def load_phase_data(config: dict) -> None:
    # Lazy import - only when this function is called
    from server_utils.front_end import generate_html_from_schematic

    global logger

    if "phases" not in config or not config["phases"]:
        return

    # Survey instruments whose licence restricts reproducing them: said once at
    # startup, on the instruments' own logger.
    try:
        from potato.survey_instruments import licence_notes
        from potato.server_utils.config_module import instrument_language_notes
        for note in licence_notes(config) + instrument_language_notes(config):
            logging.getLogger("potato.survey_instruments").warning(note)
    except Exception as e:  # noqa: BLE001 - advice must not stop the server
        logger.debug(f"Could not check survey instrument licences: {e}")

    phases = config["phases"]

    # Handle both list and dictionary formats for phases
    if isinstance(phases, list):
        # If phases is a list, use the order as defined in the list
        phase_order = [phase["name"] for phase in phases]
        # Convert list to dict for easier access
        phases_dict = {phase["name"]: phase for phase in phases}
    else:
        # Original dictionary format
        if "order" in phases:
            phase_order = phases["order"]
        else:
            phase_order = [k for k in phases.keys() if k not in ("order", "counterbalance")]
        phases_dict = phases

    logger.debug(f"[PHASE LOAD] phases: {phases}")
    logger.debug(f"[PHASE LOAD] phase_order: {phase_order}")

    logger.debug("Loading %d phases in order: %s" % (len(phase_order), phase_order))

    # Accumulate every phase's questions so display_logic references can be
    # validated across the whole SurveyFlow (a poststudy question may condition
    # on a prestudy answer). Validated once after all phases load.
    _all_phase_schemes_for_dl = []

    # Phase names in `order` with no matching definition. The loader skips
    # them, but until the order itself is pruned every other consumer still
    # believes they exist -- `/register` reads `phases.order[0]` directly and
    # parked the annotator on a phase with no registered page, so
    # `get_phase_html_fname` raised KeyError and every request, including `/`,
    # returned 500. The warning said it had recovered; it had not.
    undefined_phase_names = []

    for phase_name in phase_order:
        try:
            # Skip 'annotation' — it's handled by the main annotation flow,
            # not the phase loader. It can appear in the order for sequencing
            # but doesn't need a phase dict entry.
            if phase_name not in phases_dict:
                if phase_name == "annotation":
                    logger.debug(f"Skipping phase '{phase_name}' in loader (handled by main annotation flow)")
                else:
                    logger.warning(
                        f"Phase '{phase_name}' in order but not defined in phases config; "
                        f"dropping it from the phase order"
                    )
                    undefined_phase_names.append(phase_name)
                continue

            phase = phases_dict[phase_name]

            # A study for another runtime (jsPsych, OSWeb, ...): no questions,
            # its own page.
            from potato.runtimes.phase import is_runtime_entry, register_runtime_page, TEMPLATE
            if is_runtime_entry(phase):
                register_runtime_page(config, phase_name, phase,
                                      lambda p: get_abs_or_rel_path(p, config))
                get_user_state_manager().add_phase(
                    UserPhase.fromstr(phase["type"]), phase_name, TEMPLATE)
                logger.debug(f"Registered {phase['_kind']} phase {phase_name} as {phase['type']}")
                continue

            # Handle new format with annotation_schemes directly in phase
            if "annotation_schemes" in phase:
                phase_labeling_schemes = phase["annotation_schemes"]
                # Determine phase type by checking all annotation schemes
                if phase_labeling_schemes:
                    display_only_count = sum(
                        1 for s in phase_labeling_schemes
                        if s.get("annotation_type") == "pure_display"
                    )
                    interactive_count = len(phase_labeling_schemes) - display_only_count

                    if display_only_count > 0 and interactive_count > 0:
                        logger.warning(
                            f"Phase '{phase_name}' has mixed scheme types: "
                            f"{display_only_count} display-only and {interactive_count} interactive. "
                            f"Treating as ANNOTATION phase."
                        )
                        phase_type = UserPhase.ANNOTATION
                    elif display_only_count == len(phase_labeling_schemes):
                        phase_type = UserPhase.INSTRUCTIONS
                    else:
                        phase_type = UserPhase.ANNOTATION
                else:
                    phase_type = UserPhase.ANNOTATION
            else:
                # File-based phase. Prefer an explicit `type`; otherwise
                # infer it from the phase name when the name is itself a
                # canonical phase (e.g. a phase literally named `consent`
                # or `prestudy`). This makes the documented `phases`
                # config work even without a `type` field, while still
                # requiring an explicit `type` for custom-named phases.
                explicit_type = phase.get("type") if isinstance(phase, dict) else None
                if explicit_type:
                    phase_type = UserPhase.fromstr(explicit_type)
                else:
                    try:
                        phase_type = UserPhase.fromstr(phase_name)
                    except ValueError:
                        logger.error(
                            f"Phase '{phase_name}' has no 'type' and its name is "
                            f"not a canonical phase type"
                        )
                        raise Exception(
                            "Phase %s does not have a 'type' and its name is not "
                            "a canonical phase type (one of: consent, prestudy, "
                            "instructions, training, annotation, poststudy). Add "
                            "a 'type:' field to this phase." % phase_name
                        )

                # Instructions phase with an HTML file: register the HTML
                # directly as a template rather than parsing it as annotation
                # schemes.
                if phase_type == UserPhase.INSTRUCTIONS and "file" in phase and phase['file']:
                    phase_file = get_abs_or_rel_path(phase['file'], config)
                    if phase_file.endswith(('.html', '.htm')):
                        logger.debug(f"Instructions phase '{phase_name}' using HTML file: {phase_file}")
                        # Read the HTML and write it as a generated template
                        with open(phase_file, 'rt', encoding='utf-8') as f:
                            instructions_html = f.read()

                        # Wrap in a minimal page template for consistency
                        cur_program_dir = os.path.dirname(os.path.abspath(__file__))
                        from server_utils.front_end import get_html
                        html_template_file = os.path.join(cur_program_dir, 'templates', 'base_template_v2.html')
                        header_file = os.path.join(cur_program_dir, 'templates', 'header.html')
                        html_template = get_html(html_template_file, config)
                        header = get_html(header_file, config)
                        html_template = html_template.replace("{{ HEADER }}", header)
                        html_template = html_template.replace("{{ TASK_LAYOUT }}", instructions_html)
                        html_template = html_template.replace("{{annotation_codebook}}", "")
                        html_template = html_template.replace("{{annotation_task_name}}",
                                                              config.get("annotation_task_name", ""))
                        html_template = html_template.replace("{{keybindings}}", "")
                        html_template = html_template.replace("{{statistics_nav}}", "")

                        # Inject project-level base CSS
                        from server_utils.front_end import load_project_base_css_html
                        try:
                            project_css = load_project_base_css_html(config)
                        except FileNotFoundError:
                            project_css = ""
                        html_template = html_template.replace("{{ PROJECT_BASE_CSS }}", project_css)

                        from potato.server_utils.generated_templates import (
                            generated_template_name,
                            resolve_generated_templates_dir)
                        site_name = generated_template_name(
                            config, "%s.html" % phase_name, "_")
                        generated_dir = resolve_generated_templates_dir(
                            config["site_dir"])
                        output_html_fname = os.path.join(generated_dir, site_name)
                        with open(output_html_fname, "wt", encoding="utf-8") as outf:
                            outf.write(html_template)

                        user_state_manager = get_user_state_manager()
                        user_state_manager.add_phase(phase_type, phase_name, site_name)
                        logger.debug(f"Registered instructions phase {phase_name} with HTML {site_name}")
                        continue

                # Training and annotation phases can work without a file
                # They use the main annotation schemes from the config.
                # Training files typically contain training data items (with
                # gold_label), not annotation schemes — so always use the main
                # annotation schemes for the training phase layout.
                if phase_type in [UserPhase.TRAINING, UserPhase.ANNOTATION]:
                    phase_labeling_schemes = config.get('annotation_schemes', [])
                    # training.annotation_schemes names the subset of the main
                    # schemes the practice questions use. It was documented and
                    # never read, so training always showed every scheme.
                    wanted = (config.get('training') or {}).get('annotation_schemes')
                    if phase_type == UserPhase.TRAINING and wanted:
                        wanted = [wanted] if isinstance(wanted, str) else list(wanted)
                        known = {s.get('name') for s in phase_labeling_schemes if isinstance(s, dict)}
                        missing = [w for w in wanted if w not in known]
                        if missing:
                            from potato.server_utils.config_module import ConfigValidationError
                            raise ConfigValidationError(
                                f"training.annotation_schemes names {missing}, which are not "
                                "in annotation_schemes")
                        phase_labeling_schemes = [s for s in phase_labeling_schemes
                                                  if isinstance(s, dict) and s.get('name') in wanted]
                    logger.debug(f"Phase {phase_name} using main annotation schemes")
                else:
                    # Other phases (prestudy, poststudy, etc.)
                    # Support instrument/instruments keys for standard survey instruments
                    phase_labeling_schemes = []

                    # Handle single instrument reference
                    if "instrument" in phase:
                        from potato.survey_instruments import instrument_page_schemes
                        inst_id = phase["instrument"]
                        logger.debug(f"Phase {phase_name} loading instrument: {inst_id}")
                        phase_labeling_schemes = instrument_page_schemes(
                            inst_id, phase.get("instrument_language"))

                    # Handle multiple instruments
                    elif "instruments" in phase:
                        from potato.survey_instruments import instrument_page_schemes
                        for inst_id in phase["instruments"]:
                            logger.debug(f"Phase {phase_name} loading instrument: {inst_id}")
                            phase_labeling_schemes.extend(instrument_page_schemes(
                                inst_id, phase.get("instrument_language")))

                    # Handle file reference (can be combined with instrument)
                    if "file" in phase and phase['file']:
                        phase_scheme_fname = get_abs_or_rel_path(phase['file'], config)
                        logger.debug(f"Resolved phase file for {phase_name}: {phase_scheme_fname}")
                        file_schemes = get_phase_annotation_schemes(phase_scheme_fname)
                        _check_phase_schemes(file_schemes, phase_scheme_fname,
                                             phase_name)
                        from potato.server_utils import select_label_files
                        config_dir = (os.path.dirname(config["__config_file__"])
                                      if config.get("__config_file__") else None)
                        select_label_files.resolve_select_label_files(
                            select_label_files.file_schemes(file_schemes, phase['file']),
                            config.get("task_dir") or config_dir or os.getcwd(),
                            config_dir)
                        if phase_labeling_schemes:
                            # Append file schemes after instrument schemes
                            phase_labeling_schemes.extend(file_schemes)
                        else:
                            phase_labeling_schemes = file_schemes

                    # Require at least one source of questions
                    if not phase_labeling_schemes:
                        logger.error(f"Phase {phase_name} requires 'instrument', 'instruments', or 'file'")
                        raise Exception(
                            f"Phase {phase_name} requires 'instrument', 'instruments', or 'file' "
                            "to specify its annotation schemes"
                        )

                    # Survey/consent/instrument labels are author-written prose
                    # (often full sentences, any language), not machine identifiers,
                    # so don't title-case them by default. Without this, a label like
                    # "Ja, natürlich möchte ich teilnehmen" was humanized to
                    # "Ja, Natürlich Möchte Ich Teilnehmen" (F-049). An individual
                    # survey scheme can still opt back in with humanize_labels: true.
                    # (The TRAINING/ANNOTATION branch above reuses the main schemes
                    # and keeps their existing humanization behavior.)
                    for _survey_scheme in phase_labeling_schemes:
                        if isinstance(_survey_scheme, dict):
                            _survey_scheme.setdefault("humanize_labels", False)

            # Each phase page's own questions, so a page's required answers can
            # be checked on the server before the participant moves past it.
            if phase_type not in (UserPhase.TRAINING, UserPhase.ANNOTATION):
                config.setdefault('_phase_page_schemes', {})[phase_name] = [
                    s for s in phase_labeling_schemes if isinstance(s, dict)]

            # Remember this phase's questions for cross-phase display_logic
            # validation after all phases have loaded (see below).
            for _s in phase_labeling_schemes:
                if isinstance(_s, dict):
                    _all_phase_schemes_for_dl.append(_s)

            # Use the default templates unless specified in the phase config
            # Note: Template paths are now hardcoded in front_end.py
            # Only handle custom task_layout if specified
            task_layout_file = None
            if 'task_layout' in phase:
                task_layout_file = phase['task_layout']

            try:
                phase_html_fname = generate_html_from_schematic(
                                                phase_labeling_schemes,
                                                False, False,
                                                phase_name, config,
                                                task_layout_file)
            except KeyError as e:
                logger.error(f"Error generating HTML for phase {phase_name}: {e}")
                raise Exception("Error generating HTML for phase %s: %s" \
                                % (phase_name, str(e)))

            # Register the HTML so it's easy to find later
            user_state_manager = get_user_state_manager()
            user_state_manager.add_phase(phase_type, phase_name, phase_html_fname)
            logger.debug(f"Registered phase {phase_name} as {phase_type} with HTML {phase_html_fname}")

        except Exception as e:
            from potato.server_utils.config_module import ConfigValidationError
            if isinstance(e, ConfigValidationError):
                raise
            # A phase that cannot be built must abort the boot, not be dropped.
            # Logging and continuing produced studies that launched and were
            # completed by annotators with the entire post-study survey
            # missing -- the only trace was one ERROR line in the startup log.
            # Same reasoning as consent/prestudy gating: a phase the author
            # asked for and did not get is never the safe outcome.
            logger.error(f"Failed to load phase '{phase_name}': {e}")
            raise ConfigValidationError(
                f"Failed to load phase '{phase_name}': {e}"
            ) from e

    # Drop the undefined phases from the order the rest of the server reads, so
    # the sequence in the config matches the sequence that actually loaded.
    if undefined_phase_names and isinstance(phases, dict) and "order" in phases:
        phases["order"] = [
            name for name in phases["order"] if name not in undefined_phase_names
        ]
        get_user_state_manager().invalidate_phase_caches()

    # Validate display_logic on SurveyFlow questions now that every phase's
    # questions are known. This covers what the config-load validator misses
    # (it only sees inline annotation_schemes, not questions loaded from phase
    # JSON/instrument files): unsupported operators, references to a question
    # that exists on no phase, and circular dependencies. References may point
    # to a question on any phase (cross-page conditions, e.g. a poststudy
    # question gated on a prestudy answer). A failure aborts startup rather than
    # silently letting broken logic reach the frontend.
    if any(s.get("display_logic") for s in _all_phase_schemes_for_dl):
        from potato.server_utils.config_module import (
            validate_display_logic_references,
            ConfigValidationError,
        )
        try:
            validate_display_logic_references(_all_phase_schemes_for_dl)
        except ConfigValidationError as dl_err:
            raise ConfigValidationError(
                f"Invalid SurveyFlow display_logic: {dl_err}"
            )

    # Page-level show_when / exit_when must name questions asked on an
    # earlier page. Checked here because the questions live in phase files.
    from potato.server_utils.experiment_conditions import validate_condition_references
    validate_condition_references(config, _all_phase_schemes_for_dl)
    # prior_answers names questions that live in phase files, so it is checked here.
    from potato.server_utils.prior_answers import validate_prior_answer_references
    validate_prior_answer_references(config, _all_phase_schemes_for_dl)
    from potato.server_utils.phase_flow import has_flow_rules
    if has_flow_rules(config):
        from potato.server_utils.config_module import validate_phase_flow_references
        validate_phase_flow_references(config, config.get('_phase_page_schemes') or {})

    # Stash SurveyFlow question schemes so downstream consumers (e.g. auto-export
    # server-side hidden-answer exclusion) can reach display_logic definitions,
    # which otherwise live only in external phase files, not in config.
    config['_surveyflow_schemes'] = _all_phase_schemes_for_dl

    user_state_manager = get_user_state_manager()
    logger.debug(f"[PHASE LOAD] phase_type_to_name_to_page: {user_state_manager.phase_type_to_name_to_page}")


def get_phase_annotation_schemes(filename: str) -> list[dict]:
    '''Returns the annotation schemes for a phase from a file.'''
    from potato.server_utils.phase_files import load_phase_schemes
    return load_phase_schemes(filename)

def get_abs_or_rel_path(fname: str, config: dict) -> str:
    """
    Returns the path to the fname if it exists as specified, or if not, attempts to find
    the file in the relative paths from the config file.
    """
    import os
    logger = globals().get('logger', None)
    if logger:
        logger.debug(f"get_abs_or_rel_path: input fname={fname}")
    if os.path.exists(fname):
        if logger:
            logger.debug(f"get_abs_or_rel_path: found file at {fname}")
        return fname

    # See if we can find the file in the same directory as the config file
    dname = os.path.dirname(config["__config_file__"]) if "__config_file__" in config else os.getcwd()
    rel_path = os.path.join(dname, fname)
    if logger:
        logger.debug(f"get_abs_or_rel_path: trying {rel_path}")
    if os.path.exists(rel_path):
        if logger:
            logger.debug(f"get_abs_or_rel_path: found file at {rel_path}")
        return rel_path

    # See if we can locate the file in the current working directory
    cwd = os.getcwd()
    rel_path = os.path.join(cwd, fname)
    if logger:
        logger.debug(f"get_abs_or_rel_path: trying {rel_path}")
    if os.path.exists(rel_path):
        if logger:
            logger.debug(f"get_abs_or_rel_path: found file at {rel_path}")
        return rel_path

    # See if we can figure it out from the real path directory
    real_path = os.path.abspath(dname)
    dir_path = os.path.dirname(real_path)
    fname2 = os.path.join(dir_path, fname)
    if logger:
        logger.debug(f"get_abs_or_rel_path: trying {fname2}")
    if not os.path.exists(fname2):
        if logger:
            logger.error(f"File not found: {fname2}")
        raise FileNotFoundError("File not found: %s" % fname2)
    return fname2

#: Annotation schemes whose item "text" is often just a media file path/URL.
_TEMPORAL_MEDIA_TYPES = frozenset({
    "audio_annotation",
    "video_annotation",
    "tiered_annotation",
    "temporal_grounding",
    "speech_transcript",
})

#: File extensions that mark a string as a media path even without a slash.
_MEDIA_PATH_EXTENSIONS = (
    ".mp3", ".wav", ".ogg", ".m4a", ".flac", ".aac",
    ".mp4", ".webm", ".mov", ".avi", ".mkv",
)


#: Annotation schemes whose widget finds its media by reading the item off the
#: page (a `source_field` value or the item text) rather than through an
#: `instance_display` block, which resolves `media_directory` server-side.
_PAGE_READ_MEDIA_TYPES = frozenset({
    "video_annotation",
    "audio_annotation",
    "image_annotation",
    "spectrogram_annotation",
    "tiered_annotation",
})


def _instance_media_hrefs(project_config, annotation_schemes, record,
                          displayed_text):
    """Bare media file names on this item, mapped to the URLs Potato serves.

    The media annotation widgets read their file name straight off the page,
    from the `source_field` value or the item text. `instance_display` fields
    go through `media_href`; these did not, so an item naming `clip.webm` made
    the browser request `/clip.webm` and the player stayed empty, while the
    same file named in a `video` display field played. The widgets look each
    name up in this map (`window.potatoMediaUrl`) before loading it.

    Only names that `media_href` rewrites are listed, which means a file that
    exists under `media_directory`. URLs, rooted paths and prose are left out.
    """
    if not any(s.get("annotation_type") in _PAGE_READ_MEDIA_TYPES
               for s in (annotation_schemes or [])):
        return {}
    from potato.media.paths import media_href

    candidates = []
    if isinstance(record, dict):
        candidates.extend(v for v in record.values() if isinstance(v, str))
    if isinstance(displayed_text, str):
        candidates.append(displayed_text)

    hrefs = {}
    for raw in candidates:
        ref = raw.strip()
        if (not ref or ref in hrefs or len(ref) > 1024 or "." not in ref
                or "<" in ref or any(c.isspace() for c in ref)
                or ref.startswith("/") or "://" in ref
                or ref.startswith(("data:", "blob:"))):
            continue
        href = media_href(project_config, ref, context="media annotation")
        if href and href != ref:
            hrefs[ref] = href
    return hrefs


def _looks_like_media_path(value):
    """Heuristic: does this string look like a bare media path/URL (not prose)?

    A genuine prompt/transcript contains whitespace; a path does not. We treat a
    whitespace-free string as a path when it is a URL, contains a path separator,
    or ends in a known media extension.
    """
    if not isinstance(value, str):
        return False
    s = value.strip()
    if not s or any(c.isspace() for c in s):
        return False
    lowered = s.lower()
    if lowered.startswith(("http://", "https://", "//", "/")):
        return True
    if "/" in s or "\\" in s:
        return True
    return lowered.endswith(_MEDIA_PATH_EXTENSIONS)


def _compute_instance_text_is_media_path(annotation_schemes, item_data, displayed_text):
    """Whether the instance-text header is just the media path (so it can be hidden).

    True when a temporal-media scheme is present AND the displayed text is either
    equal to that scheme's media source field value or otherwise looks like a bare
    media path/URL. Returns False when the item carries a real prompt/transcript.
    """
    media_scheme = next(
        (s for s in (annotation_schemes or [])
         if s.get("annotation_type") in _TEMPORAL_MEDIA_TYPES),
        None,
    )
    if media_scheme is None:
        return False

    display = displayed_text.strip() if isinstance(displayed_text, str) else ""
    if not display:
        # No visible text at all — nothing to show, treat as "hide".
        return True

    source_field = (
        media_scheme.get("source_field")
        or media_scheme.get("video_key")
        or media_scheme.get("audio_key")
    )
    if source_field and isinstance(item_data, dict):
        source_value = str(item_data.get(source_field, "") or "").strip()
        if source_value and display == source_value:
            return True

    return _looks_like_media_path(display)


def _instance_dom_text_or_empty(text):
    from potato.server_utils.span_text import instance_dom_text
    return instance_dom_text(text) if isinstance(text, str) else ""


def get_displayed_text(text):
    """Render the text to display to the user in the annotation interface.

    Handles both string and list inputs. When text is a list (for dialogue
    or pairwise comparisons), it formats the list items according to list_as_text config.

    Supported prefix types:
    - alphabet: A. B. C. prefixes
    - number: 1. 2. 3. prefixes
    - bullet: • prefixes
    - none: No prefix (use for dialogue with speaker names in text)

    Additional options:
    - horizontal: Display items side-by-side (for pairwise comparison)
    - alternating_shading: Shade every other turn (for dialogue readability)
    """
    import re

    # A text field that is null, a number or a bool is a data error, and it
    # used to be a TypeError out of re.sub several branches below -- naming no
    # id, no field and no file, which on a 20k-row export leaves bisecting by
    # hand as the next move. The function already branches for dict and list;
    # it just was not total. `_warn_about_unusable_text` names the rows at
    # load time so the researcher hears about them once, with ids.
    if text is None:
        return ""
    if isinstance(text, (int, float, bool)):
        return str(text)

    # Handle dict inputs (for tree structures, agent traces, complex data)
    # Convert to JSON string for display — the actual rendering is handled by
    # display types (conversation_tree, web_agent_trace, live_agent, etc.)
    if isinstance(text, dict):
        import json as _json
        return _json.dumps(text, ensure_ascii=False, indent=2)

    # Handle list inputs (for dialogue or pairwise comparisons with list_as_text config)
    if isinstance(text, list):
        # `list_as_text: true` is what a config author writes after reading a
        # one-line "render list-valued fields as text": the sub-keys are not
        # obvious and turning the feature on is. A bare bool used to reach
        # `.get()` and raise AttributeError, so take it as "on, with defaults".
        list_config = config.get("list_as_text")
        if not isinstance(list_config, dict):
            list_config = {}
        prefix_type = list_config.get("text_list_prefix_type", "alphabet")
        horizontal = list_config.get("horizontal", False)
        alternating_shading = list_config.get("alternating_shading", False)

        formatted_items = []
        for i, item in enumerate(text):
            # Generate prefix based on type
            if prefix_type == "alphabet":
                prefix = f"<b>{chr(ord('A') + i)}.</b> "
            elif prefix_type == "number":
                prefix = f"<b>{i + 1}.</b> "
            elif prefix_type == "bullet":
                prefix = "<b>•</b> "
            elif prefix_type == "none":
                prefix = ""
            else:
                # Default to alphabet for unknown types
                prefix = f"<b>{chr(ord('A') + i)}.</b> "

            # Recursively process each item
            processed_item = get_displayed_text(item) if isinstance(item, str) else str(item)

            # Apply alternating shading for dialogue readability
            if alternating_shading:
                shade_class = "dialogue-turn-even" if i % 2 == 0 else "dialogue-turn-odd"

                # Try to extract speaker name (text before first colon)
                speaker_match = re.match(r'^([^:]+):\s*(.*)$', processed_item, re.DOTALL)
                if speaker_match:
                    speaker_name = speaker_match.group(1).strip()
                    speaker_text = speaker_match.group(2).strip()
                    # Generate a consistent color index based on speaker name
                    speaker_hash = sum(ord(c) for c in speaker_name) % 6
                    # Use span with display:block style (spans are in sanitizer allowlist)
                    formatted_items.append(
                        f'<span class="dialogue-turn {shade_class}" style="display:block;">'
                        f'<b class="dialogue-speaker speaker-color-{speaker_hash}">{speaker_name}:</b> '
                        f'{prefix}{speaker_text}</span>'
                    )
                else:
                    # No speaker detected, use simple format
                    formatted_items.append(
                        f'<span class="dialogue-turn {shade_class}" style="display:block;">{prefix}{processed_item}</span>'
                    )
            else:
                formatted_items.append(f"{prefix}{processed_item}")

        # Join based on layout type
        if horizontal:
            # Horizontal layout for pairwise comparison
            cell_width = 100 // len(formatted_items) if formatted_items else 100
            cells = [
                f'<span class="pairwise-cell" style="width:{cell_width}%;display:inline-block;vertical-align:top;padding:10px;box-sizing:border-box;">{item}</span>'
                for item in formatted_items
            ]
            text = '<span class="pairwise-container" style="display:flex;gap:20px;">' + ''.join(cells) + '</span>'
        elif alternating_shading:
            # Already wrapped in divs, join without extra breaks
            text = ''.join(formatted_items)
        else:
            # Vertical layout with double line breaks
            text = "<br/><br/>".join(formatted_items)
        return text

    # Normalize text for consistent positioning. Shared with the exporter and
    # /api/spans through span_text, which is what span offsets are measured on.
    from potato.server_utils.span_text import normalize_display_text
    return normalize_display_text(text, config.get("highlight_linebreaks", False))

# Core functions used by routes.py

def init_user_state(username):
    """
    Initialize the state for a user, returning the user state object.
    """
    usm = get_user_state_manager()
    usm.add_user(username)

    # Store the session creation time
    session['created_at'] = datetime.now(timezone.utc)

    return usm.get_user_state(username)

def is_session_valid() -> bool:
    """
    Check whether the current session has been idle longer than the timeout.

    An unstamped session counts as valid: `created_at` is written by
    :func:`init_user_state`, and a session that reached a protected route
    without going through it is a session the timeout has nothing to say about.
    Treating it as expired would sign people out for a bookkeeping gap.
    """
    stamped = session.get('last_seen_at') or session.get('created_at')
    if stamped is None:
        return True
    # A cookie session hands datetimes back timezone-aware (UTC); a stamp
    # written by an older server, or held by a server-side session, may be
    # naive local time. Compare both in UTC.
    if stamped.tzinfo is None:
        stamped = stamped.astimezone(timezone.utc)
    return datetime.now(timezone.utc) - stamped < get_session_timeout()


#: Paths served without a session. Prefixes end in "/" and are matched with
#: startswith; everything else must match exactly.
#:
#: "/" was in this list as a prefix, and `startswith("/")` is true of every
#: path there is -- so the gate below returned early on every request and no
#: session was ever checked. A prefix list that contains the root prefix is not
#: a list.
_UNAUTHENTICATED_PATHS = frozenset({
    '/', '/auth', '/register', '/favicon.ico', '/robots.txt', '/health',
    '/logout', '/forgot-password', '/reset-password',
})
_UNAUTHENTICATED_PREFIXES = ('/static/', '/api/')


@app.before_request
def before_request():
    """
    Clear a session that has been idle past the timeout, and refresh one that
    has not. Applies only to requests that already carry a signed-in user;
    anonymous requests are the login flow's business, not this gate's.
    """
    path = request.path
    # /api/ is checked too. It was exempt, and Flask re-signs a permanent
    # session on every response, so an idle-expired cookie kept working on
    # every /api route indefinitely.
    if path in _UNAUTHENTICATED_PATHS or path.startswith('/static/'):
        return None

    if 'username' not in session:
        return None

    # Skip session validation in debug mode
    if config.get("debug", False):
        return None

    if not is_session_valid():
        logger.info("Session for %s expired after %s idle; clearing it",
                    session.get('username'), get_session_timeout())
        session.clear()
        if path.startswith('/api/'):
            return jsonify({"error": "Your session expired. Sign in again."}), 401
        return redirect(url_for('home'))

    # Idle timeout, not an absolute one: a working annotator is not signed out
    # mid-shift. Stamped per request, so the clock restarts on every action.
    session['last_seen_at'] = datetime.now(timezone.utc)


def get_users():
    """
    Returns the list of users that have logged in.
    """
    return get_user_state_manager().get_user_ids()

def get_user_state(username):
    """
    Returns the user state object for the given username.
    """
    return get_user_state_manager().get_user_state(username)

def move_to_prev_instance(user_id) -> bool:
    '''Moves the user back to the previous instance and returns True if successful'''
    user_state = get_user_state(user_id)
    return user_state.go_back()

def move_to_next_instance(user_id) -> bool:
    '''Moves the user forward to the next instance and returns True if successful'''
    logger.debug(f"=== MOVE_TO_NEXT_INSTANCE START ===")
    logger.debug(f"User ID: {user_id}")

    user_state = get_user_state(user_id)
    logger.debug(f"Before navigation - current_instance_index: {user_state.get_current_instance_index()}")
    logger.debug(f"Before navigation - instance_id_ordering: {user_state.instance_id_ordering}")

    # If the user is at the end of the list, try to assign instances to the user
    if user_state.is_at_end_index():
        logger.debug(f"User {user_id} is at the end of the list, assigning new instances")
        num_assigned = get_item_state_manager().assign_instances_to_user(user_state)
        logger.debug(f"Assigned {num_assigned} new instances to user {user_id}")

    result = user_state.go_forward()
    logger.debug(f"After navigation - current_instance_index: {user_state.get_current_instance_index()}")
    logger.debug(f"Navigation result: {result}")

    logger.debug(f"=== MOVE_TO_NEXT_INSTANCE END ===")
    return result

def go_to_id(user_id: str, instance_index: int):
    '''Causes the user's view to change to the Item at the given index.'''
    user_state = get_user_state(user_id)
    user_state.go_to_index(int(instance_index))

def _training_page_context(user_state):
    """Template context specific to a training page.

    Training renders through the same generated page as every other phase, but the
    shared template's defaults are annotation-shaped: they hide the instance text
    outside the annotation phase, and they know nothing about practice questions.
    This supplies the difference — the question text, the progress counters, and the
    feedback from the last attempt (all of which TrainingState already persists).
    """
    training_state = user_state.get_training_state()
    instance = user_state.get_current_training_instance()

    text = ""
    instance_id = ""
    if instance is not None:
        data = instance.get_data()
        # Respect the project's configured text_key. Hardcoding
        # displayed_text/text meant an image project — whose text_key points at
        # the image URL field — produced an EMPTY training question, so the
        # canvas had no image to load even once its assets were wired up.
        text_key = config.get("item_properties", {}).get("text_key", "text")
        # `displayed_text` stays first: it is `get_displayed_text(question_text)`,
        # so for a list-valued practice item it holds the formatted HTML while
        # the raw field holds a Python list. What was broken was upstream --
        # load_training_data derived it from `text` alone and dropped the field
        # `text_key` names, so on an image project this whole chain resolved to
        # the practice question's prose. It now derives from text_key when the
        # instance carries it, which is what makes the branch below reachable.
        text = (data.get("displayed_text")
                or data.get(text_key)
                or data.get("text", ""))
        instance_id = instance.get_id()

    # text_as_image covers the practice question too. A researcher who turns the
    # feature on does not expect the training text to stay copyable.
    from potato.server_utils import text_to_image
    training_image = ""
    _text_as_image = text_to_image.applies(config, config.get("annotation_schemes") or [])
    if _text_as_image:
        training_image = text_to_image.image_html(text, _text_as_image)
    if training_image:
        text = ""

    total = len(training_state.training_instances)
    return {
        "is_training_page": True,
        # The shared template hides #instance-text unless this is set; without it the
        # practice question never appears on screen.
        "show_instance_text": True,
        "instance_text_heading": "Training Question",
        "instance": text,
        "instance_plain_text": _instance_dom_text_or_empty(text),
        "instance_image": training_image,
        "instance_id": instance_id,
        "training_current_question": min(training_state.get_current_question_index() + 1,
                                         total) if total else 0,
        "training_total_questions": total,
        # The number passing is checked against, so "Correct: 2" means what
        # the annotator thinks it does when only first attempts count.
        "training_correct_count": training_state.get_scored_correct_count(
            training_state.counts_retries(config)),
        "training_mistake_count": training_state.get_total_mistakes(),
        "training_show_feedback": training_state.show_feedback,
        "training_feedback": training_state.feedback_message,
        "training_feedback_type": getattr(training_state, "feedback_type", "info"),
        "training_allow_retry": training_state.allow_retry,
        # Practice questions are answered in order and there is nothing to go back to.
        "can_go_back": False,
        "jumping_to_id_disabled": True,
        "finished": training_state.get_current_question_index(),
        "total_count": total,
    }


_BLOCK_HTML_IN_INSTRUCTIONS = re.compile(
    r"<\s*(p|div|ul|ol|li|h[1-6]|table|section|details|blockquote|pre)\b",
    re.IGNORECASE)


def render_annotation_instructions(text):
    """`annotation_instructions` as HTML, whether it was written as markdown
    or as HTML.

    The template emits this with `| safe`, so HTML has always worked and the
    bundled examples use it. Markdown did not: an author who wrote
    `## Heading` and `**bold**` -- which is the most natural thing to write,
    and which the key's own documentation does nothing to discourage -- saw
    the source text on every page of their study.

    Text that already contains block-level HTML is passed through untouched.
    Running it through the markdown renderer wraps it in a paragraph and
    inserts a `<br>` between its blocks, so an existing config would render
    worse than before -- and "your instructions still work" is worth more than
    markdown inside a `<p>`.

    Everything goes through the sanitizer either way, which is what the
    `long-guidelines` example already tells authors happens.
    """
    raw = text or ""
    if not raw.strip():
        return ""
    from potato.server_utils.html_sanitizer import sanitize_html
    if _BLOCK_HTML_IN_INSTRUCTIONS.search(raw):
        return str(sanitize_html(raw))
    from potato.codebook.markdown import render_markdown
    return render_markdown(raw)


def progress_counts(username):
    """``(finished, total)`` for the navbar counter.

    Shared because phase pages render through a different function and used to
    hardcode ``0`` here: after finishing every item, the post-study page read
    "Progress 0/8", which is the one place an annotator looks to confirm they
    are done.

    Both halves count dataset items only. Attention checks and gold items are
    injected by the platform, not drawn from the pool, so they are absent from
    the denominator -- counting them in the numerator walked the counter past
    its own total ("13/12", "15/12") on a 12-item study with four injected
    items.
    """
    user_state = get_user_state(username)
    finished_count = count_dataset_items(user_state.get_annotated_instance_ids())
    # Their own outstanding assignments AND what is still free in the pool.
    # Counting only the pool told every annotator after the first that they
    # were 100% done from their first save: a hold counts against an item's
    # cap, so with two annotators on six items the pool is empty for the
    # second one while their ordering holds all six.
    remaining_count = count_dataset_items(
        get_item_state_manager().get_progress_pending_ids_for_user(user_state)
    )
    # Total = finished + remaining (so counter shows "X / Total" not "X / Remaining")
    total_count = finished_count + remaining_count

    # Cap total by max_assignments if set (so progress shows "3/6" not "3/100")
    max_assignments = user_state.get_max_assignments()
    if max_assignments >= 0:
        total_count = min(total_count, max_assignments)
    return finished_count, total_count


def _render_conditions(usm, user_state):
    """The participant's conditions for the page, assigning a cell if needed.

    Never fails a render: a manager without a condition assigner (or a test
    double without the method) simply has none to show.
    """
    ensure = getattr(usm, "ensure_conditions", None)
    if ensure is None:
        return None
    try:
        return ensure(user_state)
    except Exception as e:
        logger.warning("Could not assign conditions for rendering: %s", e)
        return None


def _tracker_page_flags(config, phase, page, interaction_tracking_client_config,
                        phase_page=False):
    """Which paradata trackers load on this page (each block's ``phases`` list).

    Returns ``authenticity_active``, ``keystroke_logging_active`` and
    ``annotation_telemetry_active`` for the template. The recording notices do
    not read them: a notice stays on every page, so the participant reads it
    before consenting. The interaction tracker always loads, because time per
    item depends on it; outside its phases it gets ``enabled: false`` and sends
    only the timing marks, as with ``interaction_tracking.enabled: false``. On
    a ``phase_page`` (consent, surveys) it also gets ``record: false`` and
    sends nothing. The server drops those posts anyway, but the flush when
    "next" is clicked lands after the phase changed, so on the annotation
    page it would be judged by annotation's ``phases`` and kept.
    """
    from potato.server_utils.config_module import tracker_active_in_phase
    if not tracker_active_in_phase(config, "interaction_tracking", phase, page):
        interaction_tracking_client_config["enabled"] = False
        if phase_page:
            interaction_tracking_client_config["record"] = False
    return {
        f"{name}_active": tracker_active_in_phase(config, name, phase, page)
        for name in ("authenticity", "keystroke_logging", "annotation_telemetry")
    }


def _tick_nothing_boxes(soup, user_state, key) -> None:
    """Tick the "Nothing to mark here" boxes stored for this item or page.

    The answer lives outside the labels (schemas/nothing_option.py), so the
    label restore walk never reaches it.
    """
    get_nothing = getattr(user_state, "get_nothing_schemas", None)
    names = get_nothing(key) if get_nothing else set()
    if not names:
        return
    for box in soup.select("input.nothing-here-checkbox"):
        if box.get("data-schema") in names:
            box["checked"] = "checked"


def get_current_page_html(config, username):
    """
    Returns the HTML for the current page that the user is on.

    For phase pages (consent, instructions, etc.), this provides minimal
    context variables needed by the shared template structure.
    """
    user_state = get_user_state(username)
    phase, page = user_state.get_current_phase_and_page()

    is_annotation_page = phase == UserPhase.ANNOTATION

    usm = get_user_state_manager()
    html_fname = usm.get_phase_html_fname(phase, page)

    from potato.runtimes.phase import render_runtime_page, runtime_pages
    if page in runtime_pages(config):
        return render_runtime_page(config, username, user_state, phase, page)

    try:
        _phase_finished, _phase_total = progress_counts(username)
    except Exception as e:
        # A phase page must still render if the counter cannot be computed.
        logger.debug("Progress counts unavailable for %s: %s", username, e)
        _phase_finished, _phase_total = 0, (
            user_state.get_assigned_instance_count()
            if hasattr(user_state, 'get_assigned_instance_count') else 0)

    # Provide context variables needed by the template
    # For phase pages, many annotation-specific fields can be empty/default
    context = {
        'username': username,
        'annotation_task_name': config.get('annotation_task_name', ''),
        'annotation_codebook_url': _sanitize_codebook_url(config.get('annotation_codebook_url', '')),
        'debug_mode': config.get('debug', False),
        'ui_debug': config.get('ui_debug', False),
        'server_debug': config.get('server_debug', False),
        'debug_phase': config.get('debug_phase', None),
        'instance': '',
        'instance_plain_text': '',
        'instance_id': '',
        # No `instance_index`: the template renders the "Instance #N" chip only
        # when it is defined, and a consent or post-study page is not an
        # instance. Setting it to 0 made every phase page claim "Instance #1".
        'finished': _phase_finished,
        'total_count': _phase_total,
        'ui_config': config.get('ui_config', {}),
        'is_annotation_page': is_annotation_page,
        'annotation_instructions': render_annotation_instructions(
            config.get('annotation_instructions', '')),
        'annotation_status': 'unlabeled',
        'instance_has_annotations': False,
        'can_go_back': usm.can_user_go_back(username),
        # Jump-to-unlabeled and go-to-#N move between annotation instances.
        # A consent, instructions or survey page has none, so the controls
        # only offered a way out of the phase -- same reasoning as the
        # missing `instance_index` above.
        'jumping_to_id_disabled': (config.get('jumping_to_id_disabled', False)
                                   or not is_annotation_page),
    }
    # Phase pages render through this path rather than render_page_with_annotations,
    # so the keystroke-tracker wiring has to be repeated here. Without it, typing
    # dynamics would be captured on the annotation page only — and the endpoint
    # stamps phase/page precisely so that free-text answers in surveys and the
    # training phase can be attributed too.
    from potato.server_utils.config_module import get_keystroke_client_config
    keystroke_client_config = get_keystroke_client_config(config)
    context['keystroke_client_config'] = keystroke_client_config
    context['keystroke_logging_enabled'] = (
        keystroke_client_config["enabled"]
        and keystroke_client_config["fidelity"] != "off"
    )

    # Same for drawing telemetry, and for the same reason: the TRAINING phase
    # renders real annotation schemes through this path, so telemetry gated only
    # on the annotation path would silently collect nothing during training --
    # which is exactly where a new annotator's drawing behaviour is most worth
    # measuring.
    from potato.server_utils.config_module import (
        get_annotation_telemetry_client_config)
    telemetry_client_config = get_annotation_telemetry_client_config(config)
    context['annotation_telemetry_client_config'] = telemetry_client_config
    context['annotation_telemetry_enabled'] = (
        telemetry_client_config["enabled"]
        and telemetry_client_config["fidelity"] != "off"
    )

    # Authenticity paradata, for the same reason again: leaving the page during
    # a survey or training item is as informative as during annotation.
    from potato.server_utils.config_module import (
        get_authenticity_client_config, get_interaction_tracking_client_config)
    context['authenticity_client_config'] = get_authenticity_client_config(config)
    context['interaction_tracking_client_config'] = (
        get_interaction_tracking_client_config(config))
    context.update(_tracker_page_flags(
        config, phase, page, context['interaction_tracking_client_config'],
        phase_page=phase not in (UserPhase.ANNOTATION, UserPhase.TRAINING)))

    # The participant's between-subjects condition, so a question's
    # display_logic can test condition.<factor> in the browser too.
    context['potato_conditions'] = _render_conditions(usm, user_state)
    # Timed trials run on annotation items only; phase pages say so
    # explicitly rather than inheriting the template default.
    context['trial_timing_client_config'] = None

    # Phase pages are rendered from the SAME template as the annotation page, so
    # they need the same asset gating. Without this, `frontend_assets` defaults
    # to {} and neither fabric.js nor image-annotation.js is loaded — which made
    # image annotation completely non-functional during TRAINING: the canvas
    # element rendered and nothing ever initialized it. Audio, video, and span
    # practice questions had the same problem.
    #
    # This is the two-render-path hazard: anything conditional added to
    # base_template_v2.html must be wired here as well as in
    # render_page_with_annotations, or the feature silently works on only half
    # the workflow.
    annotation_schemes = config.get("annotation_schemes", []) or []
    # The detector resolves the template path itself.
    context['frontend_assets'] = _detect_frontend_assets_for_page(html_fname)
    context['has_image_annotation'] = any(
        scheme.get("annotation_type") == "image_annotation"
        for scheme in annotation_schemes
    )
    context['ai_enabled'] = config.get("ai_support", {}).get("enabled", False)
    # Phase pages have no item to check, so the second look is off there; the
    # flag is set so the template never reads an undefined variable.
    context['second_look_enabled'] = False
    context['option_sets_config'] = None
    context['rationale_check_config'] = None
    context['where_to_look_config'] = None
    context['code_fit_enabled'] = False
    context['candidate_ranking_config'] = None
    context['trace_locator_config'] = None
    context['span_snap_config'] = None
    context['region_labels_config'] = None
    context['segment_proposals_config'] = None
    # Same two-path hazard. The sidebars sit behind `is_annotation_page` as
    # well, so today this only keeps the flags defined rather than falling
    # through to Jinja's `default(false)` -- but a page that renders the
    # annotation template must carry every variable that template reads, or
    # the next person to widen that condition gets a silent no-op.
    context.update(_annotation_sidebar_flags(config))
    # Phase pages are never a live session's page (see render_page_with_annotations).
    context['collab_context'] = None

    if phase == UserPhase.TRAINING:
        context.update(_training_page_context(user_state))
    rendered_html = render_template(html_fname, **context)
    soup = BeautifulSoup(rendered_html, "html.parser")

    phase_annotations = user_state.phase_to_page_to_label_to_value.get(phase, {}).get(page, {})
    _tick_nothing_boxes(soup, user_state, f"__phase_page__:{page}")
    # Ontology-backed labels: inputs for stored terms (see the annotation page).
    if phase_annotations and soup.find(attrs={"data-ontology-picker": "true"}) is not None:
        from potato.ontology.picker import add_stored_term_inputs
        _stored = {}
        for _label, _value in phase_annotations.items():
            _stored.setdefault(_label.get_schema(), {})[_label.get_name()] = _value
        add_stored_term_inputs(soup, _stored)
    for label_obj, value in phase_annotations.items():
        schema = label_obj.get_schema()
        label = label_obj.get_name()
        name = schema + ":::" + label

        input_fields = soup.find_all(["input", "select", "textarea"], {"name": name})
        if not input_fields:
            input_fields = soup.find_all(["input"], {"schema": schema, "label_name": label})

        for input_field in input_fields:
            if input_field is None:
                continue

            # Ranges and hidden inputs restore exactly as they do on the
            # annotation page. They were missing here, which is the "two
            # page-render paths" trap in CLAUDE.md: a `slider` or a `ranking`
            # answered on a survey page was stored server-side and then rendered
            # back at its default, so re-showing the page (a reload, or a
            # validation bounce) put the default in front of the respondent and
            # a resubmit overwrote the real answer. `data-server-set` is what
            # tells the client the value is an answer rather than a starting
            # position.
            if input_field.get('type') == 'range':
                input_field['value'] = value
                input_field['data-server-set'] = 'true'
                continue

            if input_field.get('type') == 'hidden':
                if isinstance(value, str):
                    input_field['value'] = value
                    input_field['data-server-set'] = 'true'
                continue

            if input_field.get('type') == 'checkbox' or input_field.get('type') == 'radio':
                if value:
                    if input_field.get('type') == 'radio':
                        # See the annotation-page restore below: label_name is the
                        # identity, `value` only disambiguates when several inputs
                        # share one label_name.
                        if len(input_fields) == 1 or input_field.get('value') == value:
                            input_field['checked'] = True
                    else:
                        input_field['checked'] = True

            if input_field.get('type') == 'text':
                if isinstance(value, str):
                    input_field['value'] = value

            if input_field.get('type') == 'number':
                input_field['value'] = str(value)

            if input_field.name == 'textarea':
                if isinstance(value, str):
                    input_field.string = value

            if input_field.name == 'select':
                if isinstance(value, str):
                    options = input_field.find_all("option", {"value": value})
                    if options:
                        # Same as the annotation-page path: drop the
                        # placeholder's `selected` explicitly.
                        for other in input_field.find_all("option"):
                            if other.has_attr("selected"):
                                del other["selected"]
                        options[0]["selected"] = "selected"

    # Per-participant question order (phases.<page>.randomize_questions).
    from potato.server_utils.question_order import apply_question_order
    _q_order, _q_new = apply_question_order(config, user_state, page, soup)
    if _q_new:
        usm.save_user_state(user_state)

    # Cross-page conditional display_logic: expose answers from OTHER phase
    # pages so a question can be shown/hidden based on an answer given on an
    # earlier SurveyFlow page (e.g. a poststudy question gated on a prestudy
    # answer). Built in the same nested {schema: {label: value}} shape as the
    # client's currentAnnotations so display-logic.js can reuse one transform.
    # The current page is excluded here — its answers already flow through the
    # normal currentAnnotations pipeline and must win over prior answers.
    from potato.server_utils.prior_answers import collect_prior_answers
    prior_raw = collect_prior_answers(user_state, exclude=(phase, page))

    if prior_raw:
        # Escape "<" so an answer containing "</script>" cannot break out of the
        # inline script (BeautifulSoup does not entity-escape script contents).
        safe_json = easy_json(prior_raw).replace("<", "\\u003c")
        script_tag = soup.new_tag("script")
        script_tag.string = "window.priorPhaseAnswersRaw = " + safe_json + ";"
        target = soup.body if soup.body else soup
        target.append(script_tag)

        # The collapse in display-logic.js needs each schema's annotation_type to know
        # that, say, a multiselect answered on an earlier page collapses to the full
        # list of selected labels rather than one arbitrary member. Types for schemas
        # on the CURRENT page are read from the DOM (every generator stamps
        # data-annotation-type on the schema form); prior-phase schemas have no markup
        # here, so ship their types alongside the answers.
        prior_types = {}
        for scheme in (config.get("_surveyflow_schemes") or []):
            if isinstance(scheme, dict) and scheme.get("name") in prior_raw:
                prior_types[scheme["name"]] = scheme.get("annotation_type")
        if prior_types:
            types_json = easy_json(prior_types).replace("<", "\\u003c")
            types_tag = soup.new_tag("script")
            types_tag.string = "window.priorPhaseAnswerTypes = " + types_json + ";"
            target.append(types_tag)

    mark_arrival_values(soup)
    from potato.server_utils.phase_flow import apply_condition_markup
    return apply_condition_markup(str(soup), context.get('potato_conditions'))

def _prior_answer_blocks(username: str) -> list:
    """The ``prior_answers`` blocks for ``username``; empty when the key is unset."""
    if not config.get("prior_answers"):
        return []
    from potato.server_utils.prior_answers import render_prior_answer_blocks
    try:
        user_state = get_user_state_manager().get_user_state(username)
    except Exception as e:
        logger.warning(f"prior_answers: no user state for {username}: {e}")
        return []
    return render_prior_answer_blocks(config, user_state)


def _sanitize_codebook_url(url: str) -> str:
    """Sanitize codebook URL to prevent javascript: and other dangerous protocols."""
    if not url:
        return ""
    stripped = url.strip()
    # Block dangerous URL schemes
    lower = stripped.lower().replace('\t', '').replace('\n', '').replace('\r', '')
    for scheme in ('javascript:', 'vbscript:', 'data:'):
        if lower.startswith(scheme):
            logger.warning(f"Blocked dangerous scheme in annotation_codebook_url: {scheme}")
            return ""
    return stripped


def _scheme_is_required(scheme: dict) -> bool:
    """Check if an annotation scheme is marked as required.

    A display-only type (ANSWERLESS_TYPES) never is: it has nothing to answer.
    """
    from potato.server_utils.annotation_values import ANSWERLESS_TYPES
    if scheme.get("annotation_type") in ANSWERLESS_TYPES:
        return False
    if scheme.get("required") is True:
        return True

    lr = scheme.get("label_requirement", {})
    if lr is True:
        return True
    if isinstance(lr, dict) and lr.get("required") is True:
        return True
    return False


def _scheme_has_required_annotation(user_state, instance_id: str, scheme: dict) -> bool:
    """Check whether a required scheme has any annotation value for an instance."""
    schema_name = scheme.get("name", "")

    # "Nothing to mark here" answers a marking scheme that offers it
    # (schemas/nothing_option.py). Kept outside the labels.
    get_nothing = getattr(user_state, "get_nothing_schemas", None)
    if get_nothing is not None and schema_name in get_nothing(instance_id):
        from potato.server_utils.schemas.nothing_option import offers_nothing_option
        if offers_nothing_option(scheme):
            return True

    label_annotations = user_state.instance_id_to_label_to_value.get(instance_id, {})

    # A required cloze needs every blank, as the page requires; one filled
    # blank (or whitespace) posted directly is not an answer.
    if scheme.get("annotation_type") == "cloze":
        from potato.server_utils.schemas.cloze import all_blanks_filled
        given = {k.get_name(): v for k, v in label_annotations.items()
                 if hasattr(k, "get_schema") and k.get_schema() == schema_name}
        item_data = None
        if scheme.get("source_field"):
            try:
                item_data = get_item_state_manager().get_item(instance_id).get_data()
            except Exception:
                item_data = None
        return all_blanks_filled(scheme, given, item_data)
    # An empty JSON structure ("[]", a tier map of empty lists) is what a
    # widget writes once the annotator clears it, and is not an answer.
    from potato.server_utils.annotation_values import value_has_answer
    kind = scheme.get("annotation_type")
    for label_key, value in label_annotations.items():
        if hasattr(label_key, "get_schema") and label_key.get_schema() == schema_name:
            name = label_key.get_name() if hasattr(label_key, "get_name") else ""
            if value_has_answer(value, kind, name):
                return True

    # Spans, links and events count only when they belong to this scheme. Any
    # span on the item used to answer every required scheme, so marking one
    # entity let a required radio, image or triage question go unanswered.
    # span_link, coreference and event_annotation keep their answers in the
    # link and event stores; their spans sit under another scheme
    # (`span_schema`), so the old check passed them with no link or event.
    def _belongs(entry):
        return hasattr(entry, "get_schema") and entry.get_schema() == schema_name

    span_annotations = user_state.instance_id_to_span_to_value.get(instance_id) or {}
    if any(_belongs(span) for span in span_annotations):
        return True

    if kind in ("span_link", "coreference") and hasattr(user_state, "get_link_annotations"):
        links = user_state.get_link_annotations(instance_id) or {}
        if any(_belongs(link) for link in links.values()):
            return True
    if kind == "event_annotation" and hasattr(user_state, "get_event_annotations"):
        events = user_state.get_event_annotations(instance_id) or {}
        if any(_belongs(event) for event in events.values()):
            return True

    return False


def _scheme_misses_required_label(user_state, instance_id: str, scheme: dict) -> bool:
    """Whether a scheme with `required_label` lacks every one of those labels.

    The page enforced this ("I agree" must be ticked) and phase pages check it
    on the server (routes._unmet_required_labels), but an annotation page
    checked only `required`, so a direct POST skipped it.
    """
    from potato.server_utils.annotation_values import FALSEY, required_label_set
    wanted = required_label_set(scheme)
    if not wanted:
        return False
    schema_name = scheme.get("name", "")
    chosen = set()
    for label_key, value in (
            user_state.instance_id_to_label_to_value.get(instance_id, {}) or {}).items():
        if not (hasattr(label_key, "get_schema") and label_key.get_schema() == schema_name):
            continue
        if value in FALSEY or (isinstance(value, str) and not value.strip()):
            continue
        chosen.add(label_key.get_name())
        if isinstance(value, str):
            chosen.add(value)
    return not (chosen & wanted)


def _flat_annotations_for_instance(user_state, instance_id: str) -> dict:
    """`{schema: value}` for one instance, in the shape display_logic compares.

    Goes through the same collapse as `flatten_phase_annotations` (phase pages)
    and the browser. This used to be its own loop that kept the label NAME for
    every entry, so a slider stored as `{Label("rating", "slider"): "7"}`
    flattened to `{"rating": "slider"}`, a `rating gt 5` follow-up was always
    hidden, and the server never required it. It also dropped an answer of 0.
    """
    from potato.server_utils.answer_collapse import collapse_answers

    entries: dict = {}
    for label_key, value in (
        user_state.instance_id_to_label_to_value.get(instance_id, {}) or {}
    ).items():
        if not hasattr(label_key, "get_schema"):
            continue
        name = label_key.get_name() if hasattr(label_key, "get_name") else None
        entries.setdefault(label_key.get_schema(), []).append((name, value))
    schema_types = {
        s.get("name"): s.get("annotation_type")
        for s in (config.get("annotation_schemes", []) or [])
        if isinstance(s, dict) and s.get("name")
    }
    # The assigned condition is the lowest layer, as in the browser, so a
    # scheme gated on condition.<factor> is required in the cell that shows it.
    from potato.server_utils.phase_flow import CONDITION_PREFIX, conditions_for
    flat = {CONDITION_PREFIX + f: v for f, v in conditions_for(user_state).items()}
    flat.update(collapse_answers(entries, schema_types))
    return flat


def _hidden_scheme_names(user_state, instance_id: str) -> set:
    """Schemes whose `display_logic` condition is not met for this instance."""
    schemes = config.get("annotation_schemes", []) or []
    if not any(isinstance(s, dict) and s.get("display_logic") for s in schemes):
        return set()
    try:
        from potato.server_utils.display_logic import compute_hidden_schemas
        return compute_hidden_schemas(
            schemes, _flat_annotations_for_instance(user_state, instance_id))
    except Exception:
        logger.warning(
            "display_logic could not be evaluated for %s; required-answer "
            "checking will treat every scheme as visible", instance_id,
            exc_info=True)
        return set()


def _instance_meets_required_annotation_rules(user_state, instance_id: str) -> list:
    """Return the names of required schemes that are still unsatisfied.

    A scheme hidden by its own `display_logic` is skipped. Without that, a
    required follow-up behind a condition is unsatisfiable the moment the
    condition is false: the annotator cannot see the question, cannot answer
    it, and every save is refused with a 400 they are never shown. The task
    validates, previews and screenshots cleanly, so nothing catches it before
    an annotator is stuck on the first item that takes the other branch.

    `display_logic` plus `required` is the natural way to write a gated
    follow-up, which is why this has to work rather than be documented around.
    """
    # A timed trial that ran out (trial_timing) has no answer by design.
    trials = getattr(user_state, "instance_id_to_trial", None)
    if trials:
        from potato.trial_timing import excuses_required_answer
        if excuses_required_answer(trials.get(str(instance_id))):
            return []
    hidden = _hidden_scheme_names(user_state, instance_id)
    unsatisfied = []
    for scheme in config.get("annotation_schemes", []):
        name = scheme.get("name", "unknown")
        if name in hidden:
            continue
        if _scheme_is_required(scheme) and not _scheme_has_required_annotation(user_state, instance_id, scheme):
            unsatisfied.append(name)
        elif _scheme_misses_required_label(user_state, instance_id, scheme):
            unsatisfied.append(name)
        elif _text_scheme_too_short(user_state, instance_id, scheme):
            unsatisfied.append(name)
    return unsatisfied


def _text_scheme_too_short(user_state, instance_id: str, scheme: dict) -> bool:
    """Whether a text scheme holds text shorter than its ``min_chars``.

    The page blocks Next on this, so a direct POST must not get past it.
    An optional scheme with no text is not short (see short_text_labels).
    """
    if scheme.get("annotation_type") != "text":
        return False
    from potato.server_utils.schemas.textbox import short_text_labels, text_min_chars
    if not text_min_chars(scheme):
        return False
    schema_name = scheme.get("name", "")
    given = {
        k.get_name(): v
        for k, v in (user_state.instance_id_to_label_to_value.get(instance_id, {}) or {}).items()
        if hasattr(k, "get_schema") and k.get_schema() == schema_name
    }
    return bool(short_text_labels(scheme, given, _scheme_is_required(scheme)))


def _is_user_adjudicator(username: str) -> bool:
    """Check if a user is an authorized adjudicator."""
    adj_mgr = get_adjudication_manager()
    if adj_mgr and adj_mgr.adj_config.enabled:
        return adj_mgr.is_adjudicator(username)
    return False


def _annotator_dashboard_enabled() -> bool:
    """Whether the opt-in annotator progress dashboard is enabled (default off).

    Accepts both ``annotator_dashboard: true`` and the dict form
    ``annotator_dashboard: {enabled: true, ...}``.
    """
    raw = config.get("annotator_dashboard", False)
    if raw is True:
        return True
    if isinstance(raw, dict):
        return bool(raw.get("enabled", False))
    return False


_SIDEBAR_GATE_WARNED: set[str] = set()


def _annotation_sidebar_flags(cfg) -> dict:
    """Which of the three universal sidebars this task actually has.

    Memos, search-and-claim and the codebook tray used to be *self-gating*: the
    template loaded all three on every annotation page and each one probed its
    own API to find out whether the feature was on. Almost no task enables any
    of them, so the common case was nine failed requests per page view -- five
    503s from the codebook blueprint, two from memos, a 403 from search -- and
    a console noisy enough to hide a real error.

    The server already knows the answer, so it says so here and the template
    omits the markup and the script entirely. Each predicate is imported from
    the blueprint that enforces it, so the client and the API cannot disagree
    about what is enabled.
    """
    def gate(name, fn):
        # A broken subsystem degrades to "off", matching what already happens
        # to its blueprint: routes.py registers all three inside a try, so an
        # import failure has always meant the feature is absent. Warn once
        # rather than per request -- this runs on every page render.
        try:
            return bool(fn())
        except Exception:
            if name not in _SIDEBAR_GATE_WARNED:
                _SIDEBAR_GATE_WARNED.add(name)
                logger.warning(
                    "%s gate is unavailable; the sidebar will stay off", name,
                    exc_info=True)
            return False

    def memos():
        from potato.memos.api import memos_enabled
        return memos_enabled(cfg)

    def codebook():
        from potato.codebook.api import codebook_enabled
        return codebook_enabled(cfg)

    def search_claim():
        from potato.search.service import search_settings
        return (search_settings(cfg) or {}).get("annotator_claim")

    flags = {
        "memos_enabled": gate("memos", memos),
        "codebook_ui_enabled": gate("codebook", codebook),
        "search_claim_enabled": gate("search", search_claim),
        # The navbar's link to /collab (live collaborative sessions).
        "collab_lobby_enabled": bool((cfg.get("collab") or {}).get("enabled")),
    }
    # The memo composer's starting visibility (annotation_ui.visibility).
    # The select always sends its value, so the default in post_memo only
    # ever reached API callers; the page has to start on it as well.
    try:
        from potato.memos.api import _default_visibility
        flags["memo_default_visibility"] = _default_visibility(cfg)
    except Exception:
        flags["memo_default_visibility"] = "private"
    return flags


def _strip_machine_fields(record, username, instance_id):
    from potato.assist_holdout import strip_holdout_fields
    from potato.labeling_engine.integration.hooks import strip_machine_fields
    record = strip_holdout_fields(config, strip_machine_fields(record, username, instance_id),
                                  username, instance_id)
    return _strip_cloze_answers(record)


def _strip_private_keys(record):
    """``record`` without the fields named in ``item_properties.private_keys``."""
    private = (config.get("item_properties") or {}).get("private_keys") or []
    if not private or not isinstance(record, dict):
        return record
    return {k: v for k, v in record.items() if k not in private}


def annotator_record(record, user_state, username, instance_id):
    """The item as this annotator's browser may receive it.

    Every path that sends item data to the page goes through here: the page's
    ``instance_data`` and ``[data-instance-json]``, the instance display, and
    the instance-data APIs. It drops machine labels, held-out
    pre-annotations, cloze answers and ``private_keys``, and puts pairwise
    candidates in the order this annotator is shown them. The page used to
    carry the item in data order beside the shuffled candidates, so the
    source order (and any model name in the data) could be read off it.
    """
    record = _strip_private_keys(_strip_machine_fields(record, username, instance_id))
    if isinstance(record, dict):
        record = dict(record)
        _apply_pairwise_order(record, user_state, username, instance_id)
    return record


def _strip_cloze_answers(record):
    """Drop item fields that hold cloze answer keys (never sent to the page)."""
    from potato.server_utils.schemas.cloze import strip_answer_fields
    return strip_answer_fields(config, record)


def _json_script_elements(values: dict) -> str:
    """One ``<script type="application/json">`` element per key.

    The values carry item data, which the researcher imported but did not
    write, so a field can contain ``</script>``. ``script_safe_json`` escapes
    ``<``, ``>`` and ``&`` so no value can close its element, and the id is
    attribute-escaped.
    """
    from html import escape as _attr
    from potato.server_utils.json import script_safe_json
    return "".join(
        f'<script id="{_attr(str(key), quote=True)}" type="application/json"> '
        f'{script_safe_json(value)} </script>'
        for key, value in values.items())


def _empty_prelabel(value) -> bool:
    """Whether a prediction suggests nothing: None, an empty string, list or
    object, an empty ``{"errors": []}``, or a JSON string of any of these."""
    if value is None or value == "":
        return True
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return False
    if value is None or value == {}:
        return True
    if isinstance(value, dict) and set(value) <= {"errors", "score"}:
        value = value.get("errors")
    return isinstance(value, list) and not value


def visible_pre_annotations(username: str, instance_id: str, item):
    """``(pre_annotation_data, engine_request, held_out)``: the machine
    answers this person may see on this item.

    The page and ``/api/spans`` both ask this, so a span prelabel the page
    would not show is not handed to the span manager either.
    """
    # Extract pre-annotation data if quality control is enabled
    pre_annotation_data = None
    qc_manager = get_quality_control_manager()
    if qc_manager:
        pre_annotation_data = qc_manager.extract_pre_annotations(instance_id, item.get_data())

    # The labeling engine's request on this item, if this person holds one.
    # A blind request (calibration, certification, audit) is how the engine
    # learns how often the machines are wrong, so nothing a machine said may
    # reach the page: no pre-annotation, no inline judge, no AI assistant. A
    # shown (verify) request seeds the machine's answer through the same
    # pre-annotation path, which also records it as a seed.
    engine_request = None
    if config.get("labeling_engine", {}).get("enabled"):
        from potato.labeling_engine.integration.hooks import request_context
        engine_request = request_context(username, instance_id)
        if engine_request is not None and engine_request.get("visibility") == "blind":
            pre_annotation_data = None
        elif engine_request is not None and (engine_request.get("shown") or {}).get("value") is not None:
            pre_annotation_data = {**(pre_annotation_data or {}),
                                   engine_request["schema"]: engine_request["shown"]["value"]}

    # The study's no-assistance comparison group (ai_support.holdout): no
    # pre-annotation, no inline judge, and (below) no AI or chat assets.
    # Attention checks and gold standards are in that group (is_held_out).
    from potato.assist_holdout import is_held_out as _is_held_out, surface_on as _surface_on
    held_out = _is_held_out(config, username, instance_id)
    # An assistance arm without pre_annotation (assist_experiment) gets none
    # either; surface_on is true for every pair when there is no experiment.
    if held_out or not _surface_on(config, username, instance_id, "pre_annotation"):
        pre_annotation_data = None
    return pre_annotation_data, engine_request, held_out


def mark_arrival_values(soup) -> None:
    """Copy each blob input's rendered value into ``data-arrived-value``.

    The page's autosave saves a blob input only when it differs from what
    the item arrived with. Read from the page, that baseline is not reliable:
    on a hidden input, setting ``.value`` also rewrites the ``value``
    attribute, so a widget that wrote an empty answer while it set itself up
    (region_caption, before its canvas loaded) replaced the arrival value,
    and the prelabel filling it in then read as an edit and was stored.

    Other hidden answer inputs get it too: in a live session, a widget that
    writes a default while it sets itself up (table_grid) must not count as
    an unsaved edit (collab.js).
    """
    for element in soup.find_all("input", class_="annotation-data-input"):
        element["data-arrived-value"] = element.get("value", "") or ""
    for element in soup.find_all("input", attrs={"type": "hidden"}, class_="annotation-input"):
        if not element.has_attr("data-arrived-value"):
            element["data-arrived-value"] = element.get("value", "") or ""


def _second_look_enabled(config) -> bool:
    block = (config.get("decision_assist") or {})
    return bool(block.get("enabled") and (block.get("second_look") or {}).get("enabled"))


def render_page_with_annotations(username: str, *, instance_id: str = None,
                                 viewer: str = None, collab: dict = None):
    '''
    When annotating, shows the current instance to the user with any annotations
    they may have made. This method is called when the user is in the annotation
    phase and is currently annotating.

    ``username`` is whose annotations the page shows and saves. On an ordinary
    page that is the person viewing it. A live collaborative session passes the
    team user here, with:

    - ``instance_id``: the item to show, in place of the owner's own cursor
      (each member has their own position in the team's items);
    - ``viewer``: the person looking at the page, for the identity the
      template shows and checks (adjudicator link, header name);
    - ``collab``: the session context for the template. Per-person extras keyed
      on the session user server-side (AI assistance, chat, agent proxy,
      Boundary Lab, Truth Serum, Think-Aloud, timed trials) are off on these
      pages, and the item is not stamped as served to the team.
    '''

    # Hacky nonsense
    global emphasis_corpus_to_schemas

    viewer = viewer or username
    is_collab = collab is not None

    user_state = get_user_state_manager().get_user_state(username)
    phase, page = user_state.get_current_phase_and_page()

    is_annotation_page = phase == UserPhase.ANNOTATION

    if instance_id is not None:
        item = (get_item_state_manager().get_item(instance_id)
                if get_item_state_manager().has_item(instance_id) else None)
        if item is None:
            logger.warning(f"Cannot render unknown instance {instance_id} for {username}")
            return redirect(url_for("home"))
    else:
        item = user_state.get_current_instance()
    if item is None:
        logger.warning(
            f"User {username} has no valid current instance after loading state"
        )
        if not user_state.has_remaining_assignments():
            get_user_state_manager().advance_phase(username)
        return redirect(url_for("home"))

    instance_id = item.get_id()
    if instance_id in user_state.instance_id_ordering:
        instance_index = user_state.instance_id_ordering.index(instance_id)
    else:
        instance_index = user_state.get_current_instance_index()

    # Stamp when the SERVER handed this item over. `min_response_time` used to
    # be checked against a number the annotator's own client reported, which is
    # the one number in the exchange the party being measured has a motive to
    # change. Recorded here because this is the moment the item reaches them.
    if is_annotation_page and not is_collab:
        _qc = get_quality_control_manager()
        if _qc is not None:
            _qc.record_item_served(username, instance_id)

    pre_annotation_data, engine_request, assist_held_out = \
        visible_pre_annotations(username, instance_id, item)

    # LLM-judge inline suggestion (judge ↔ human alignment). Reads a persisted
    # judge prediction for this instance/schema; optionally computes on demand.
    # Withheld on the same terms as the pre-annotations.
    judge_prediction = _get_inline_judge_prediction(instance_id, item)
    from potato.assist_holdout import experiment_settings as _experiment, surface_on as _surface_on
    if assist_held_out or (engine_request is not None
                           and engine_request.get("visibility") == "blind") \
            or not _surface_on(config, username, instance_id, "pre_annotation"):
        judge_prediction = None
    # A machine answer on the page before the annotator's own is assistance:
    # recorded once per item, so the reference monitor and the arms report do
    # not count the answer as unassisted (potato/ai/exposure.py).
    if is_annotation_page and not is_collab and (pre_annotation_data or judge_prediction):
        try:
            from potato.ai.exposure import exposures, log_exposure
            if not exposures(user_state, instance_id, "pre_annotation"):
                shown = sorted(pre_annotation_data) if isinstance(pre_annotation_data, dict) else []
                log_exposure(user_state, instance_id, "", "pre_annotation", "before_answer",
                             shown=shown, judge=bool(judge_prediction))
        except Exception as exc:  # noqa: BLE001 - never block the page on the record
            logger.debug("pre-annotation exposure not recorded: %s", exc)

    # Signal-based triage: why was this item prioritized in the queue?
    triage_info = _get_triage_info(item)

    # DEBUG: Add detailed logging
    logger.debug(f"=== RENDER_PAGE_WITH_ANNOTATIONS START ===")
    logger.debug(f"Username: {username}")
    logger.debug(f"User state current_instance_index: {user_state.get_current_instance_index()}")
    logger.debug(f"User state instance_id_ordering: {user_state.instance_id_ordering}")
    logger.debug(f"Current instance ID: {instance_id}")

    # print('instance_id: ', instance_id)

    # directly display the prepared displayed_text
    item_data = item.get_data() if hasattr(item, "get_data") else {}
    text_key = config.get("item_properties", {}).get("text_key", "text")
    raw_text = None
    if isinstance(item_data, dict):
        raw_text = item_data.get("displayed_text")
        if raw_text is None:
            raw_text = item_data.get(text_key, item_data.get("text"))

    if raw_text is None:
        raw_text = item.get_displayed_text() if hasattr(item, "get_displayed_text") else item.get_text()

    text = raw_text if "displayed_text" in (item_data or {}) else get_displayed_text(raw_text)
    # print('displayed_text: ', text)

    # Save the original plain text BEFORE any span rendering
    # This is needed for the frontend to calculate correct span positions
    # The data-original-text attribute must contain plain text (no HTML span tags)
    # while the DOM content contains the rendered HTML with span highlights
    # Strip HTML tags to get actual plain text for position calculations
    # The text the browser holds once the instance is sanitized and rendered:
    # tags contribute nothing and entities one character. That is what the
    # offset walk in span-core measures, so it is the offset basis.
    from potato.server_utils.span_text import instance_dom_text
    original_plain_text = instance_dom_text(text)

    # text_as_image: the annotator sees a picture of the instance instead of the
    # words, so the page must not carry the text anywhere. Blanking `text` and
    # `original_plain_text` here also empties var_elems and the template's
    # data-original-text. See server_utils/text_to_image.py for what the feature
    # stops and what it does not.
    from potato.server_utils import text_to_image
    instance_image = ""
    # The cohort-resolved `annotation_schemes` local is not bound until later
    # in this function, so read the config list. It is the superset, and
    # applies() switches the feature off for any media scheme in it, which
    # is the safe direction.
    _text_as_image = text_to_image.applies(
        config, config.get("annotation_schemes") or [])
    if _text_as_image:
        instance_image = text_to_image.image_html(text, _text_as_image)
    if instance_image:
        text = ""
        original_plain_text = ""
        item_data = text_to_image.without_text(item_data, text_key)

    var_elems = {
        "instance": { "text": text },
        "emphasis": list(emphasis_corpus_to_schemas)
    }

    # Include full instance data for dynamic schemas (extractive_qa, text_edit,
    # error_span, card_sort, conjoint) that need fields beyond text_key
    if item_data and isinstance(item_data, dict):
        # Pairwise candidates come from the item's own data and are laid out by
        # the client in the order it receives them, so swapping them means
        # permuting the list (in annotator_record) -- there is no markup to
        # reorder afterwards. Always showing A before B is the position bias
        # the whole feature exists for: it does not cancel across annotators,
        # it inflates agreement while biasing the estimate.
        var_elems["instance_data"] = {
            k: v for k, v in annotator_record(item_data, user_state,
                                              username, instance_id).items()
            if isinstance(v, (str, int, float, bool, list))
        }
        apply_conjoint_profiles(var_elems["instance_data"], user_state,
                                username, instance_id)

    # also save the displayed text in the metadata dict
    # instance_id_to_data[instance_id]['displayed_text'] = text

    # Stored spans (and span prelabels) are NOT marked up in the instance text
    # here. span-core.js draws every span as an overlay from /api/spans, which
    # serves the stored spans and, while the annotator has none, the prelabels.
    # This used to also wrap each span inline in a padded, coloured
    # `.span-highlight`, so a reloaded page drew its spans twice and its text
    # sat ~10px further right per preceding span than the same page after a
    # span was drawn client-side: link and event arcs moved on reload, and a
    # teammate's span applied live in a collaborative session never matched
    # what the next reload showed. The page now renders the text one way,
    # annotated or not.

    # If the admin has specified that certain keywords need to be highlighted,
    # post-process the selected instance so that it now also has colored span
    # overlays for keywords. This also include label suggestions for the user.
    #
    # NOTE: this code is probably going to break the span annotation's
    # understanding of the instance. Need to check this...
    schema_content_to_prefill = []

    #prepare label suggestions
    label_suggestion_json = get_label_suggestions(item, config, schema_content_to_prefill)

    var_elems["suggestions"] = list(label_suggestion_json)

    # Pass BWS items data to frontend JS
    if config.get("bws_config") or config.get("ibws_config"):
        var_elems["bws_items"] = item.get_data().get("_bws_items", [])
    else:
        # A bws scheme with options_field: best and worst of the item's own options.
        from potato.server_utils.bws_options import bws_items_of, options_scheme
        if options_scheme(config) is not None:
            var_elems["bws_items"] = bws_items_of(item.get_data(), config,
                                                  str(instance_id))
    # Fill in the kwargs that the user wanted us to include when rendering the page
    kwargs = {}
    for kw in config["item_properties"].get("kwargs", []):
        if kw in item.get_data():
            kwargs[kw] = item.get_data()[kw]

    all_statistics = get_user_state(username).generate_user_statistics()

    # TODO: Display plots for agreement scores instead of only the overall score
    # in the statistics sidebar
    # all_statistics['Agreement'] = get_agreement_score('all', 'all', return_type='overall_average')
    # print(all_statistics)

    # Set the html file as surveyflow pages when the instance is a not an
    # annotation page (survey pages, prestudy pass or fail page).
    # When the user's cohort binds its own annotation schemes, serve that
    # cohort's pre-generated site file; otherwise fall back to the default.
    html_file = config["site_file"]
    cohort_site_files = config.get("cohort_site_files") or {}
    if cohort_site_files:
        try:
            from potato.server_utils.cohort_schemes import get_cohort_scheme_resolver
            _cohort = get_cohort_scheme_resolver().get_cohort_for_user(username)
            if _cohort and _cohort in cohort_site_files:
                html_file = cohort_site_files[_cohort]
        except Exception as e:
            logger.debug(f"Cohort site-file selection skipped: {e}")

    var_elems_html = _json_script_elements(var_elems)

    # Shea: Test for AI suggestion
    # ai_hints = get_ai_hints(text)

    # Flask will fill in the things we need into the HTML template we've created,
    # replacing {{variable_name}} with the associated text for keyword arguments

        # Calculate progress counter values
    if is_collab and collab.get("item_ids") is not None:
        # A team works through its session's items, not the open pool.
        finished_count = sum(1 for iid in collab["item_ids"]
                             if user_state.has_annotated(iid))
        total_count = len(collab["item_ids"])
    else:
        finished_count, total_count = progress_counts(username)

    # Determine annotation status for the status badge (three-state)
    annotation_status = "unlabeled"
    # Labels only: a timed trial that ran out left no label on the item.
    _has_labeled = getattr(user_state, "has_labeled", user_state.has_annotated)
    if _has_labeled(instance_id):
        unsatisfied = _instance_meets_required_annotation_rules(user_state, instance_id)
        annotation_status = "labeled" if not unsatisfied else "in_progress"
    instance_has_annotations = (annotation_status != "unlabeled")

    # Get UI configuration from config
    ui_config = config.get("ui", {})
    # Resolve the schemes for this user's cohort (falls back to the global
    # annotation_schemes when per-cohort schemas are not configured).
    try:
        from potato.server_utils.cohort_schemes import get_cohort_scheme_resolver
        annotation_schemes = get_cohort_scheme_resolver().get_schemes_for_user(username)
    except Exception:
        annotation_schemes = config.get("annotation_schemes", [])

    # Add layout configuration to ui_config for JavaScript access
    if config.get("layout"):
        ui_config = dict(ui_config)  # Make a copy to avoid modifying the original
        ui_config["layout"] = config["layout"]

    # Detect if any annotation scheme is video_annotation type (or tiered_annotation with video media)
    # This is used to customize the display (show "Video to Annotate:" instead of "Text to Annotate:")
    has_video_annotation = any(
        scheme.get("annotation_type") == "video_annotation"
        or (scheme.get("annotation_type") == "tiered_annotation" and scheme.get("media_type") == "video")
        for scheme in annotation_schemes
    )

    # Detect if any annotation scheme is audio_annotation type (or tiered_annotation with audio media)
    # This is used to customize the display (hide "Text to Annotate:" for audio-focused tasks)
    has_audio_annotation = any(
        scheme.get("annotation_type") == "audio_annotation"
        or (scheme.get("annotation_type") == "tiered_annotation" and scheme.get("media_type") == "audio")
        for scheme in annotation_schemes
    )

    # Detect if any annotation scheme is image_annotation type
    # This is used to customize the display (show "Image to Annotate:" instead of "Text to Annotate:")
    has_image_annotation = any(
        scheme.get("annotation_type") == "image_annotation"
        for scheme in annotation_schemes
    )

    # For temporal media schemes the item's "text" is often just the media file
    # path/URL. When that is the case we hide the redundant header (the player IS
    # the content); but if the item has a genuine prompt/transcript we still show
    # it. See base_template_v2.html instance-display branches.
    instance_text_is_media_path = _compute_instance_text_is_media_path(
        annotation_schemes, item_data, original_plain_text
    )
    instance_media_hrefs = _instance_media_hrefs(
        config, annotation_schemes, item_data, original_plain_text
    )

    # Initialize display_html before it's referenced by _detect_frontend_assets_for_page
    display_html = ""

    frontend_assets = _detect_frontend_assets_for_page(html_file, display_html)

    # Check if AI support is enabled (for conditional loading of visual_ai_assistant.js)
    ai_enabled = config.get("ai_support", {}).get("enabled", False)
    if (engine_request is not None and engine_request.get("visibility") == "blind") \
            or assist_held_out:
        ai_enabled = False
    # An assistance arm with none of the hint assistants (assist_experiment).
    if ai_enabled and _experiment(config) is not None and not any(
            _surface_on(config, username, instance_id, s)
            for s in ("suggestion", "keywords", "rationales")):
        ai_enabled = False

    # Check if agent proxy is configured (for conditional loading of agent-chat.js/css).
    # Presence alone used to be enough, so `enabled: false` still loaded the
    # assets and initialised the backend -- harmless while nothing renders,
    # and not once something does.
    agent_proxy_enabled = _agent_proxy_enabled(config)

    # Check if chat support is enabled (for conditional loading of llm-chat-sidebar assets)
    chat_enabled = config.get("chat_support", {}).get("enabled", False)
    if (engine_request is not None and engine_request.get("visibility") == "blind") \
            or assist_held_out:
        # The chat assistant can be asked for the answer, so it is off too.
        chat_enabled = False
    if chat_enabled and not _surface_on(config, username, instance_id, "chat"):
        chat_enabled = False
    if is_collab:
        # These keep per-person state server-side, keyed on the session user,
        # and a collaborative page saves under the team. Off until each is
        # taught which of the two it belongs to.
        ai_enabled = chat_enabled = agent_proxy_enabled = False

    # Second look (decision_assist.second_look): load its script, and ask the
    # model about this item now, so the check at Next is a lookup. The script
    # loads on every annotation page of the study (whether a pair is checked
    # is decided at Next, on the server) so its presence says nothing.
    # Option sets (decision_assist.option_sets): which schemes get them. The
    # names are not secret; the sets themselves come from /api/option_sets.
    option_sets_config = None
    if not is_collab and (config.get("decision_assist") or {}).get("enabled"):
        from potato.ai.option_sets import eligible, settings as option_set_settings
        if option_set_settings(config)["enabled"]:
            names = [x["name"] for x in eligible(config)]
            if names:
                option_sets_config = {"schemes": names,
                                      "show": option_set_settings(config)["show"]}
    # Rationale check (decision_assist.rationale_check): which text boxes are
    # read, and against which scheme. Whether a pair is checked (its arm) is
    # decided on the server, so the list is the same for every annotator.
    rationale_check_config = None
    if not is_collab and (config.get("decision_assist") or {}).get("enabled"):
        try:
            from potato.ai.decision_assist import get_decision_assist
            from potato.ai.rationale_check import page_pairs, settings as rc_settings
            pairs = page_pairs(config, get_decision_assist(config))
            if pairs:
                rationale_check_config = {"pairs": pairs,
                                          "min_chars": rc_settings(config)["min_chars"]}
        except Exception as e:  # noqa: BLE001 - a model problem must not break the page
            logger.info("rationale check skipped: %s", e)
    # Where to look (decision_assist.where_to_look): which schemes' questions
    # the paragraphs are scored against; the marks come from the route.
    where_to_look_config = None
    if not is_collab and (config.get("decision_assist") or {}).get("enabled"):
        from potato.ai.where_to_look import settings as wtl_settings
        wtl = wtl_settings(config)
        if wtl["enabled"] and wtl["schemes"]:
            where_to_look_config = {"schemes": list(wtl["schemes"])}
    # Code-definition check (decision_assist.code_fit_check): whether the
    # check runs is decided per coding on the server.
    code_fit_enabled = bool(not is_collab
                            and (config.get("decision_assist") or {}).get("enabled")
                            and ((config.get("decision_assist") or {}).get("code_fit_check")
                                 or {}).get("enabled"))
    # Candidate ranking (decision_assist.candidate_ranking): which pickers
    # ask the model for an order.
    candidate_ranking_config = None
    if not is_collab and (config.get("decision_assist") or {}).get("enabled"):
        from potato.ai.candidate_ranking import settings as cr_settings
        cr = cr_settings(config)
        if cr["enabled"]:
            candidate_ranking_config = {"kinds": list(cr["kinds"]), "chips": cr["chips"]}
    # First-error locator (decision_assist.trace_locator).
    trace_locator_config = None
    if not is_collab and (config.get("decision_assist") or {}).get("enabled"):
        from potato.ai.trace_locator import settings as tl_settings
        tl = tl_settings(config)
        if tl["enabled"] and tl["schemes"]:
            trace_locator_config = {"schemes": list(tl["schemes"]),
                                    "verdict": (tl["verdict"] or {}).get("scheme")}
    # Span snapping, region label suggestions and segment proposals: which
    # schemes the page scripts watch. Whether a pair gets them is decided on
    # the server.
    def _watched(key):
        block = config.get(key) or {}
        if is_collab or not isinstance(block, dict) or not block.get("enabled") \
                or not block.get("schemes"):
            return None
        return {"schemes": list(block["schemes"])}
    span_snap_config = _watched("span_snapping")
    region_labels_config = _watched("region_labels")
    segment_proposals_config = _watched("segment_proposals")
    second_look_enabled = _second_look_enabled(config) and not is_collab
    if second_look_enabled:
        try:
            from potato.ai.decision_assist import get_decision_assist
            from potato.ai.second_look import eligible_schemes
            from potato.assist_holdout import surface_on
            assist = get_decision_assist(config)
            if assist is not None and surface_on(config, username, instance_id, "second_look"):
                assist.prefetch(instance_id, [x["name"] for x in eligible_schemes(config, assist)])
        except Exception as e:  # noqa: BLE001 - a model problem must not break the page
            logger.info("second look prefetch skipped: %s", e)

    # Boundary Lab (counterfactual boundary probing): conditional assets + JS config
    boundary_client_config = None
    boundary_block = config.get("boundary_probing", {})
    if boundary_block.get("enabled", False):
        from potato.boundary import get_boundary_manager
        boundary_manager = get_boundary_manager()
        if boundary_manager and boundary_manager.boundary_config.schema:
            bc = boundary_manager.boundary_config
            boundary_client_config = {
                "schema": bc.schema,
                "debounce_ms": bc.debounce_ms,
                "rationale_on_flip": bc.rationale_on_flip,
            }
    if is_collab:
        boundary_client_config = None
    boundary_enabled = boundary_client_config is not None
    # Keystroke logging (typing dynamics on free-text fields): conditional asset
    # + JS config. Detection thresholds stay server-side; see
    # get_keystroke_client_config.
    from potato.server_utils.config_module import get_keystroke_client_config
    keystroke_client_config = get_keystroke_client_config(config)
    keystroke_logging_enabled = (
        keystroke_client_config["enabled"]
        and keystroke_client_config["fidelity"] != "off"
    )
    # Annotation telemetry (drawing dynamics on geometry schemas): conditional
    # asset + JS config. Screening thresholds stay server-side; see
    # get_annotation_telemetry_client_config.
    from potato.server_utils.config_module import (
        get_annotation_telemetry_client_config)
    annotation_telemetry_client_config = get_annotation_telemetry_client_config(config)
    annotation_telemetry_enabled = (
        annotation_telemetry_client_config["enabled"]
        and annotation_telemetry_client_config["fidelity"] != "off"
    )
    # Authenticity paradata (page-level, every task type) and the switch for the
    # general interaction tracker. Thresholds stay server-side.
    from potato.server_utils.config_module import (
        get_authenticity_client_config, get_interaction_tracking_client_config)
    authenticity_client_config = get_authenticity_client_config(config)
    interaction_tracking_client_config = get_interaction_tracking_client_config(config)
    tracker_page_flags = _tracker_page_flags(
        config, phase, page, interaction_tracking_client_config)
    # The participant's between-subjects condition (display_logic can test it).
    potato_conditions = _render_conditions(get_user_state_manager(),
                                           get_user_state_manager().get_user_state(username))
    # Timed trials (trial_timing): this item's timing, and when it was served.
    from potato import trial_timing as _trial_timing
    trial_timing_client_config = None
    if is_annotation_page and not is_collab:
        trial_timing_client_config = _trial_timing.client_config(config, item.get_data())
        if trial_timing_client_config is not None:
            _trial_timing.record_served(user_state, instance_id)
    # Truth Serum (surprisingly-popular scoring): conditional assets + JS config
    truth_serum_client_config = None
    if config.get("truth_serum", {}).get("enabled", False):
        from potato.truth_serum import get_truth_serum_manager
        ts_manager = get_truth_serum_manager()
        if ts_manager and ts_manager.ts_config.schema:
            truth_serum_client_config = {
                "schema": ts_manager.ts_config.schema,
                "question": ts_manager.ts_config.question,
            }
    if is_collab:
        truth_serum_client_config = None
    truth_serum_enabled = truth_serum_client_config is not None
    # Think-Aloud (voice rationales): conditional assets + JS config
    thinkaloud_client_config = None
    if config.get("thinkaloud", {}).get("enabled", False):
        from potato.thinkaloud import get_thinkaloud_manager
        ta_manager = get_thinkaloud_manager()
        if ta_manager and ta_manager.ta_config.schema:
            ta = ta_manager.ta_config
            thinkaloud_client_config = {
                "schema": ta.schema,
                "chunk_seconds": ta.chunk_seconds,
                "require_spoken_label": ta.require_spoken_label,
            }
    if is_collab:
        thinkaloud_client_config = None
    thinkaloud_enabled = thinkaloud_client_config is not None

    # Check if live agent is enabled (for conditional loading of live-agent assets)
    live_agent_enabled = bool(config.get("live_agent"))

    # Get pre-annotation configuration
    pre_annotation_config = {}
    qc_manager = get_quality_control_manager()
    if qc_manager:
        pre_annotation_config = qc_manager.get_pre_annotation_config()

    # Check if instance_display is configured (new explicit display mode)
    has_instance_display = "instance_display" in config
    display_html = ""
    display_template_vars = {}
    # The item as THIS annotator sees it: an `interactive_chat` field carries
    # their own finished conversation (stored per user, never on the shared
    # item), and stays empty -- a fresh chat panel -- for everyone else.
    user_item_data = item.get_data()
    if has_instance_display:
        from potato.agent_chat_store import with_user_transcript
        user_item_data = with_user_transcript(config, user_item_data,
                                              username, instance_id)
        # A peak model's peaks are suggestions on the spectrum the scheme
        # binds, beside the detector's; the display sees only its own field,
        # so they travel under an internal key, on the terms prelabels do.
        from potato.server_utils.displays.spectrum_display import model_peaks_by_field
        _model_peaks = model_peaks_by_field(config, pre_annotation_data)
        if _model_peaks:
            user_item_data = dict(user_item_data, _model_peaks=_model_peaks)

    if has_instance_display:
        try:
            display_renderer = get_instance_display_renderer(config)
            display_template_vars = display_renderer.get_template_variables(
                annotator_record(user_item_data, user_state, username, instance_id))
            display_html = display_template_vars.get("display_html", "")
            logger.debug(f"Instance display rendered: {len(display_html)} chars")
        except Exception as e:
            logger.error(f"Error rendering instance display: {e}")
            has_instance_display = False  # Fall back to legacy mode

    frontend_assets = _detect_frontend_assets_for_page(html_file, display_html)

    # Warm the HTTP cache for the next instance's media while the annotator
    # works on this one, so Next does not begin with a blank wait.
    # Follows the owner's cursor, which a collaborative page does not use.
    prefetch_urls = [] if is_collab else _next_instance_prefetch_urls(user_state)

    # Get IBWS round info if active
    ibws_round_info = None
    if config.get("ibws_config"):
        from potato.ibws_manager import get_ibws_manager
        ibws_mgr = get_ibws_manager()
        if ibws_mgr:
            ibws_round_info = ibws_mgr.get_round_info()

    rendered_html = render_template(
        html_file,
        username=viewer,
        # This is what instance the user is currently on (may contain span HTML)
        instance=text,
        # Original plain text without span HTML (for data-original-text attribute)
        instance_plain_text=original_plain_text,
        # Empty unless text_as_image is on, so the template branch is inert.
        instance_image=instance_image,
        # Wrapped so that a data column named after an Item attribute — a
        # "labels" column feeding {{instance_obj.labels[0]}} — still reaches
        # the template. See TemplateItem.
        instance_obj=TemplateItem(item),
        # Full record dict so schemas like process_reward / trajectory_eval
        # can bind to structured fields (e.g. structured_turns) via the
        # [data-instance-json] element. Transcript-consuming schemes also get a
        # normalized "_transcripts" index attached here, so they accept every
        # format the audio_dialogue display does (see transcripts/binding.py).
        instance_record=enrich_transcript_record(
            annotator_record(item_data if instance_image else user_item_data,
                             user_state, username, instance_id),
            config, base_dir=config.get("task_dir")
        ),
        instance_id=instance_id,
        instance_index=instance_index,
        # The counter the annotator reads. It must be the same count the
        # denominator is built from -- `get_annotation_count()` includes the
        # injected quality-control items, which are absent from `total_count`,
        # so the bar walked past its own total.
        finished=finished_count,
        total_count=total_count,
        alert_time_each_instance=config.get("alert_time_each_instance", 10000000),
        statistics_nav=all_statistics,
        var_elems=var_elems_html,
        # Pass annotation schemes to the template
        annotation_schemes=annotation_schemes,
        annotation_task_name=config["annotation_task_name"],
        debug=config.get("debug", False),
        ui_config=ui_config,
        has_video_annotation=has_video_annotation,
        has_audio_annotation=has_audio_annotation,
        has_image_annotation=has_image_annotation,
        instance_text_is_media_path=instance_text_is_media_path,
        instance_media_hrefs=instance_media_hrefs,
        ai_enabled=ai_enabled,
        second_look_enabled=second_look_enabled,
        option_sets_config=option_sets_config,
        rationale_check_config=rationale_check_config,
        where_to_look_config=where_to_look_config,
        code_fit_enabled=code_fit_enabled,
        candidate_ranking_config=candidate_ranking_config,
        trace_locator_config=trace_locator_config,
        span_snap_config=span_snap_config,
        region_labels_config=region_labels_config,
        segment_proposals_config=segment_proposals_config,
        # Pre-annotation data for model predictions
        pre_annotations=pre_annotation_data,
        pre_annotation_config=pre_annotation_config,
        # LLM-judge inline suggestion (judge ↔ human alignment)
        judge_prediction=judge_prediction,
        # Labeling engine request on this item (blind / verify / resolve note)
        engine_request=engine_request,
        # The header's "Grid" link. Annotation pages only: phase pages do not
        # pass it, so consent and instructions show no link to the grid.
        grid_view_enabled=bool((config.get("grid_view") or {}).get("enabled")),
        # No model assistance for this annotator on this item: the browser
        # tools (interactive and text-prompt segmentation) read it from
        # window.config. Phase pages leave it unset, which reads as false.
        assist_withheld=bool(assist_held_out or (
            engine_request is not None and engine_request.get("visibility") == "blind")),
        # Signal-based triage badge (why this item was prioritized)
        triage_info=triage_info,
        # Instance display (new explicit display mode)
        has_instance_display=has_instance_display,
        display_html=display_html,
        display_fields=display_template_vars.get("display_fields", {}),
        display_raw=display_template_vars.get("display_raw", {}),
        span_targets=display_template_vars.get("span_targets", []),
        multi_span_mode=display_template_vars.get("multi_span_mode", False),
        frontend_assets=frontend_assets,
        prefetch_urls=prefetch_urls,
        # Agent proxy (for conditional loading of agent-chat assets)
        agent_proxy_enabled=agent_proxy_enabled,
        # Chat support (for conditional loading of llm-chat-sidebar assets)
        chat_enabled=chat_enabled,
        # Boundary Lab (counterfactual boundary probing)
        boundary_enabled=boundary_enabled,
        keystroke_logging_enabled=keystroke_logging_enabled,
        keystroke_client_config=keystroke_client_config,
        annotation_telemetry_enabled=annotation_telemetry_enabled,
        annotation_telemetry_client_config=annotation_telemetry_client_config,
        authenticity_client_config=authenticity_client_config,
        interaction_tracking_client_config=interaction_tracking_client_config,
        **tracker_page_flags,
        potato_conditions=potato_conditions,
        boundary_client_config=boundary_client_config,
        # Truth Serum (surprisingly-popular scoring)
        truth_serum_enabled=truth_serum_enabled,
        truth_serum_client_config=truth_serum_client_config,
        # Think-Aloud (voice rationales, rule-based label phrases)
        thinkaloud_enabled=thinkaloud_enabled,
        thinkaloud_client_config=thinkaloud_client_config,
        # Live agent (for conditional loading of live-agent assets)
        live_agent_enabled=live_agent_enabled,
        # Annotation instructions (collapsible banner)
        annotation_instructions=render_annotation_instructions(
            config.get("annotation_instructions", "")),
        # The participant's own earlier survey answers (prior_answers). Read
        # from the viewer: on a collaborative page `username` is the team.
        prior_answer_blocks=_prior_answer_blocks(viewer),
        # Adjudication: show link for adjudicators
        is_adjudicator=_is_user_adjudicator(viewer),
        # Annotator progress dashboard nav link (opt-in, off by default)
        annotator_dashboard_enabled=_annotator_dashboard_enabled(),
        annotation_codebook_url=_sanitize_codebook_url(config.get("annotation_codebook_url", "")),
        # Annotation status indicator (three-state: labeled/in_progress/unlabeled)
        annotation_status=annotation_status,
        instance_has_annotations=instance_has_annotations,
        # if this is an annotation page
        is_annotation_page=is_annotation_page,
        # IBWS round info (for round banner)
        ibws_round_info=ibws_round_info,
        # Hide back button when on first instance with no previous phase
        can_go_back=((instance_index > 0) if is_collab else
                     (get_user_state_manager().can_user_go_back(username)
                      and not (trial_timing_client_config is not None
                               and _trial_timing.back_navigation_disabled(config)))),
        trial_timing_client_config=trial_timing_client_config,
        # Hide jump-to-ID navigation controls when disabled
        jumping_to_id_disabled=config.get("jumping_to_id_disabled", False),
        # Hotkey review mode (auto-advance when all required schemas complete)
        review_mode=config.get("review_mode", {}) or {},
        # Universal sidebars (memos / search-and-claim / codebook tray). Off
        # unless the task enables them; see _annotation_sidebar_flags.
        **_annotation_sidebar_flags(config),
        # Live collaborative session context (None on an ordinary page).
        collab_context=collab,
        # ai=ai_hints,
        **kwargs
    )

    # Parse the page so we can programmatically reset the annotation state
    # to what it was before
    soup = BeautifulSoup(rendered_html, "html.parser")

    # Item-driven cloze passages become real inputs before the restore below.
    if soup.find(attrs={"data-cloze-source": True}) is not None:
        from potato.server_utils.schemas.cloze import fill_item_passages
        fill_item_passages(soup, config, item.get_data())

    # If the user has annotated this before, walk the DOM and fill out what they
    # did
    annotations = get_annotations_for_user_on(username, instance_id)
    # What the annotator had stored before any pre-fill, for deciding which
    # pre-filled answers the page shows (and so badges and locks).
    stored_before_seed = annotations

    # If no annotations yet, check for pre-annotations (model predictions).
    # NOTE: get_annotations_for_user_on returns an empty dict {} (not None) for a
    # user with no annotations, so guard on falsiness rather than `is None`.
    if not annotations and pre_annotation_data:
        logger.debug(f"Applying pre-annotations for instance {instance_id}")
        # Note what the model answered before the annotator saw it. An accepted
        # seed is otherwise indistinguishable from an independent answer, so a
        # study using `pre_annotation` cannot report its own model-acceptance
        # rate from its own data. The mirror of `final_annotation` on the
        # ai_support side.
        try:
            from potato.interaction_tracking import (
                get_or_create_behavioral_data as _get_bd)
            _bd = _get_bd(
                user_state.instance_id_to_behavioral_data, instance_id)
            if hasattr(_bd, "record_pre_annotation_seeds"):
                _bd.record_pre_annotation_seeds(dict(pre_annotation_data))
        except Exception as exc:  # pragma: no cover - never block the page
            logger.debug("Could not record pre-annotation provenance: %s", exc)
        scheme_dict = {}
        annotations = defaultdict(dict)
        for it in config['annotation_schemes']:
            if it['annotation_type'] in ['radio', 'multiselect']:
                it['label2value'] = {(l if type(l) == str else l['name']):str(i+1) for i,l in enumerate(it['labels'])}
            scheme_dict[it['name']] = it

        for schema_name, predicted_value in pre_annotation_data.items():
            if schema_name not in scheme_dict:
                logger.debug(f"Pre-annotation schema {schema_name} not found in annotation schemes")
                continue

            scheme = scheme_dict[schema_name]
            if scheme['annotation_type'] in ['radio', 'multiselect']:
                # predicted_value should be a label name. Store the LABEL NAME as
                # the value (not the label2value index): the renderer below checks
                # a radio when input.value == value, and the radio's value
                # attribute is the label name. This matches how a returning
                # user's restored annotations are stored.
                known = scheme.get('label2value', {})
                for name in _prelabel_names(predicted_value):
                    if name in known:
                        annotations[schema_name][name] = name
            elif scheme['annotation_type'] in ['text']:
                if "labels" not in scheme:
                    # {"label": "...", "confidence": ...} pre-filled its repr.
                    from potato.quality_control import prelabel_text
                    _text = prelabel_text(predicted_value)
                    if _text:
                        annotations[schema_name]['text_box'] = _text
            elif scheme['annotation_type'] in ['likert', 'slider', 'number']:
                # A likert with an explicit `labels:` list renders as a RADIO
                # group -- `generate_likert_layout` switches on exactly this
                # condition -- so its inputs carry the label names and nothing
                # reads a value stored under "slider". Seeding one checked no
                # button and logged nothing: the item came up blank while the
                # radio scheme beside it came up pre-filled.
                if scheme['annotation_type'] == 'likert' and 'labels' in scheme:
                    known = {(l if isinstance(l, str) else l.get('name')): True
                             for l in scheme['labels']}
                    matched = [name for name in _prelabel_names(predicted_value)
                               if name in known]
                    for name in matched:
                        annotations[schema_name][name] = name
                    if not matched:
                        logger.warning(
                            f"Pre-annotation '{predicted_value}' for likert "
                            f"schema '{schema_name}' matches none of its "
                            f"labels {sorted(str(k) for k in known)}; nothing "
                            f"will be pre-selected")
                else:
                    # A trained model's prediction is {"label": "3",
                    # "confidence": ...}; its str() was stored as the value.
                    if isinstance(predicted_value, (dict, list)):
                        names = _prelabel_names(predicted_value)
                        predicted_value = names[0] if names else ""
                    if predicted_value not in (None, ""):
                        if scheme['annotation_type'] == 'likert':
                            # A likert without `labels` is a row of radios
                            # whose label_name is the scale point ("1".."size").
                            # Stored under "slider" it matched no input, so the
                            # scale came up blank. 4.0 and "4" both mean "4".
                            point = predicted_value
                            if isinstance(point, float) and point.is_integer():
                                point = int(point)
                            point = str(point).strip()
                            annotations[schema_name][point] = point
                        else:
                            # A number box's input is labelled "number"; stored
                            # under "slider" it never reached the box.
                            key = ('number' if scheme['annotation_type'] == 'number'
                                   else 'slider')
                            annotations[schema_name][key] = str(predicted_value)
            elif scheme['annotation_type'] in ('image_annotation', 'spatial_annotation',
                                               'tiered_annotation', 'spectrogram_annotation',
                                               'audio_annotation'):
                # Image annotations live in a single hidden input under the
                # "_data" label. The DOM walk below has a dedicated fallback for
                # it (`if not input_fields and label == "_data"`), which sets the
                # value plus data-server-set='true' -- exactly the path a
                # returning user's saved annotations already take, and which
                # ImageAnnotationManager._loadExistingAnnotations() deserializes.
                #
                # The value must be a JSON *array* of client-shaped objects; see
                # potato.export.cv_utils.to_client_object. A point cloud's
                # objects work the same way (spatial_utils' contract: metres in
                # the sensor frame, with `frame` and `track_id` on a sequence),
                # restored by the viewer's _restoreFromInput.
                # A tiered annotation is one JSON object, {"annotations":
                # {tier: [...]}}, read back by _loadExistingAnnotations().
                if scheme['annotation_type'] == 'spectrogram_annotation':
                    # An untouched prefill is saved on Next as the annotator's
                    # reviewed answer (source: import kept), so entries that
                    # are not boxes must not reach the page at all.
                    from potato.server_utils.acoustic_tables import clean_prefill
                    predicted_value, dropped = clean_prefill(predicted_value)
                    if dropped:
                        logger.warning(
                            f"Pre-annotation for spectrogram schema {schema_name}: "
                            f"{len(dropped)} entr{'y' if len(dropped) == 1 else 'ies'} "
                            f"left out because they are not boxes with a start_s and "
                            f"end_s ({', '.join(dropped[:5])})")
                if scheme['annotation_type'] == 'tiered_annotation':
                    # A chord or key value the server would refuse (a model's
                    # "Cmaj7") made every save of the item fail; it is emptied
                    # here, so the span stays for the annotator to type.
                    from potato.server_utils.schemas.tiered_annotation import clean_prefill
                    parsed = predicted_value
                    if isinstance(parsed, str):
                        try:
                            parsed = json.loads(parsed)
                        except ValueError:
                            parsed = None
                    if isinstance(parsed, dict):
                        predicted_value, notes = clean_prefill(scheme, parsed)
                        for note in notes:
                            logger.warning(f"Pre-annotation for tiered schema {schema_name}, "
                                           f"item {item.get_id()}: {note}")
                # An audio timeline is also one object, {"segments":
                # [{start_time, end_time, label}]}, read back by
                # AudioAnnotationManager._loadExistingAnnotations().
                if scheme['annotation_type'] == 'image_annotation':
                    # Shapes the canvas can draw as they are: a normalized
                    # points/bbox outline converted, anything it would drop
                    # or repair on load left out (the repair or the loss was
                    # saved as the annotator's answer).
                    from potato.server_utils.prelabel_values import client_shapes
                    parsed = predicted_value
                    if isinstance(parsed, str):
                        try:
                            parsed = json.loads(parsed)
                        except ValueError:
                            parsed = None
                    if isinstance(parsed, list):
                        labels = [str(l.get('name') if isinstance(l, dict) else l)
                                  for l in scheme.get('labels') or []]
                        predicted_value, dropped = client_shapes(parsed, labels or None)
                        if dropped:
                            logger.warning(
                                f"Pre-annotation for image schema {schema_name}: {dropped} "
                                f"shape(s) left out that the canvas cannot show as they are")
                if scheme['annotation_type'] == 'spatial_annotation':
                    # The same for a point cloud: an object the viewer cannot
                    # place, or with no label of the scheme, is left out.
                    from potato.server_utils.prelabel_values import client_spatial
                    parsed = predicted_value
                    if isinstance(parsed, str):
                        try:
                            parsed = json.loads(parsed)
                        except ValueError:
                            parsed = None
                    if isinstance(parsed, list):
                        labels = [str(l.get('name') if isinstance(l, dict) else l)
                                  for l in scheme.get('labels') or []]
                        predicted_value, dropped = client_spatial(parsed, labels or None)
                        if dropped:
                            logger.warning(
                                f"Pre-annotation for spatial schema {schema_name}: {dropped} "
                                f"object(s) left out that the viewer cannot show")
                if isinstance(predicted_value, str):
                    annotations[schema_name]['_data'] = predicted_value
                elif isinstance(predicted_value, list) or (
                        isinstance(predicted_value, dict)
                        and scheme['annotation_type'] in ('tiered_annotation',
                                                          'audio_annotation')):
                    annotations[schema_name]['_data'] = json.dumps(predicted_value)
                else:
                    logger.warning(
                        f"Pre-annotation for {scheme['annotation_type']} schema {schema_name} must be a "
                        f"list of annotation objects or a JSON string, got "
                        f"{type(predicted_value).__name__}"
                    )
            elif scheme['annotation_type'] in _PRELABEL_TYPES:
                # A ranking's order, a BWS pick, soft-label sliders, a gloss
                # or a conversation tree: hidden inputs (or sliders) the DOM
                # walk below fills and marks server-set.
                values = _prelabel_values(scheme, predicted_value,
                                          item.get_data() if hasattr(item, "get_data") else None,
                                          config)
                if values:
                    annotations[schema_name].update(values)
                elif not _empty_prelabel(predicted_value):
                    # An empty prediction (no earlier errors, no shapes) is a
                    # valid "nothing to suggest", not a misfit.
                    logger.warning(
                        f"Pre-annotation for {scheme['annotation_type']} schema "
                        f"'{schema_name}' does not fit the scheme; nothing will "
                        f"be pre-filled")
            elif (scheme['annotation_type'] == 'pairwise'
                  and str(scheme.get('mode') or '').lower() == 'scale'):
                # A reward model's scale prediction is in data order, negative
                # preferring the first candidate; under randomize_order it is
                # mirrored to where this annotator sees the cards.
                value = (predicted_value.get('value')
                         if isinstance(predicted_value, dict) else predicted_value)
                try:
                    value = float(value)
                except (TypeError, ValueError):
                    value = None
                if value is not None:
                    from potato.server_utils import presentation_order as _po
                    order = _po.item_order(scheme, item.get_data(), username,
                                           instance_id)
                    if order:
                        recorded = _po.record(user_state, instance_id,
                                              {schema_name: order})
                        order = recorded.get(schema_name) or order
                    shown = _po.source_pairwise_values(
                        scheme, {'scale_value': value}, order or [0, 1])
                    shown_value = float(shown['scale_value'])
                    annotations[schema_name]['scale_value'] = (
                        str(int(shown_value)) if shown_value.is_integer()
                        else str(shown_value))
            elif (scheme['annotation_type'] == 'pairwise'
                  and str(scheme.get('mode') or 'binary').lower() == 'binary'):
                # A preference model (llm-dpo) predicts in data order, "A"
                # being the first candidate. The page stores the letter of the
                # card SHOWN first, so under randomize_order the prediction
                # is swapped to where this annotator sees that candidate, by
                # the same order the page lays the cards out in.
                choices = [n for n in _prelabel_names(predicted_value)
                           if n in ('A', 'B', 'tie', 'neither')]
                if choices:
                    from potato.server_utils import presentation_order as _po
                    order = _po.item_order(scheme, item.get_data(), username,
                                           instance_id)
                    if order:
                        recorded = _po.record(user_state, instance_id,
                                              {schema_name: order})
                        order = recorded.get(schema_name) or order
                    shown = _po.source_pairwise_values(
                        scheme, {'selection': choices[0]}, order or [0, 1])
                    annotations[schema_name]['selection'] = shown['selection']
                else:
                    logger.warning(
                        f"Pre-annotation '{predicted_value}' for pairwise schema "
                        f"'{schema_name}' is not A, B, tie or neither; nothing "
                        f"will be pre-selected")
            elif scheme['annotation_type'] == 'span':
                # Not an input value, so nothing for this DOM walk to set.
                # /api/spans hands span prelabels to span-core.js (through
                # _span_annotations_from_pre_annotations()), which draws them.
                pass
            else:
                logger.debug(f"Pre-annotation not yet supported for {scheme['annotation_type']}")

    # convert the label suggestions into annotations for front-end rendering
    # (empty dict, like None, means "no user annotations yet")
    if not annotations and schema_content_to_prefill:
        scheme_dict = {}
        annotations = defaultdict(dict)
        for it in config['annotation_schemes']:
            if it['annotation_type'] in ['radio', 'multiselect']:
                it['label2value'] = {(l if type(l) == str else l['name']):str(i+1) for i,l in enumerate(it['labels'])}
            scheme_dict[it['name']] = it
        for s in schema_content_to_prefill:
            if scheme_dict[s['name']]['annotation_type'] in ['radio', 'multiselect']:
                # Store the label NAME as value so the renderer matches the
                # radio/checkbox input's value attribute (not the index).
                annotations[s['name']][s['label']] = s['label']
            elif scheme_dict[s['name']]['annotation_type'] in ['text']:
                if "labels" not in scheme_dict[s['name']]:
                    annotations[s['name']]['text_box'] = s['label']
            else:
                logger.warning('Label suggestions not supported for annotation_type %s, please submit a github issue to get support' % scheme_dict[s['name']]['annotation_type'])
    logger.debug("annotation schemes with values: %s", sorted(annotations) if isinstance(annotations, dict) else type(annotations).__name__)
    # Ontology-backed labels (label_source): a picked term has no input in the
    # cached template, so add one per stored term for the walk below to fill.
    if annotations and soup.find(attrs={"data-ontology-picker": "true"}) is not None:
        from potato.ontology.picker import add_stored_term_inputs
        add_stored_term_inputs(soup, annotations)
    if annotations is not None:
        # Reset the state
        for schema_name, label_dict in annotations.items():
            # this needs to be fixed, there is a chance that we get incorrect type
            if not isinstance(label_dict, dict):
                logger.warning(f"Skipping {schema_name}: Expected dict but got {type(label_dict)} -> {label_dict}")
                continue

            for label_name, value in label_dict.items():
                schema = schema_name
                label = label_name
                name = schema + ":::" + label

                # Find all the input, select, and textarea tags with this name
                # (which was annotated) and figure out which one to fill in
                input_fields = soup.find_all(["input", "select", "textarea"], {"name": name})

                # For radio buttons, the name attribute is just the schema (not schema:::label)
                # because all radio buttons in a group must have the same name for HTML mutual exclusivity
                # So we also search by schema and label_name attributes
                if not input_fields:
                    input_fields = soup.find_all(
                        ["input"],
                        {"schema": schema, "label_name": label}
                    )

                # For image/audio/video annotation data, the hidden input has name=schema_name
                # and the label is "_data"
                if not input_fields and label == "_data":
                    input_fields = soup.find_all(
                        ["input"],
                        {"name": schema, "class": "annotation-data-input"}
                    )
                    logger.debug(f"Looking for annotation-data-input with name={schema}, found {len(input_fields)}")

                for input_field in input_fields:

                    if input_field is None:
                        logger.debug(f"No input for {name}")
                        continue

                    # If it's a range input (slider, soft_label, vas, constant_sum
                    # in slider mode), set the value attribute so loadAnnotations()
                    # reads it back -- and mark it server-set.
                    #
                    # The flag is not decoration: a range always reports a value, so
                    # loadAnnotations() and validateRequiredFields() both treat one
                    # as an answer only when data-server-set or data-modified says
                    # where the value came from. Setting the value without the flag
                    # meant a stored slider answer was rendered but not adopted, so
                    # a *required* slider the annotator had already answered blocked
                    # Next for good the moment they navigated back to it.
                    if input_field.get('type') == 'range':
                        input_field['value'] = value
                        input_field['data-server-set'] = 'true'
                        continue

                    if input_field.get('type') == 'checkbox' or input_field.get('type') == 'radio':
                        if value:
                            if input_field.get('type') == 'radio':
                                # label_name is the identity; `value` is only a
                                # tie-break for the rare case where several inputs
                                # share one label_name. Requiring an exact value match
                                # here means any change to how a value is derived
                                # silently stops old answers restoring — a likert
                                # stored under sequential_key_binding, for instance,
                                # kept its label_name but had its value rewritten.
                                if len(input_fields) == 1 or input_field.get('value') == value:
                                    input_field['checked'] = True
                            else:
                                # For checkboxes, set checked
                                input_field['checked'] = True

                    # Handle text inputs - set value attribute
                    if input_field.get('type') == 'text':
                        if isinstance(value, str):
                            input_field['value'] = value

                    # Handle number inputs - set value attribute
                    if input_field.get('type') == 'number':
                        input_field['value'] = str(value)

                    # Handle textareas - set content between tags (not value attribute)
                    # Textareas don't have a type attribute, check tag name instead
                    if input_field.name == 'textarea':
                        if isinstance(value, str):
                            input_field.string = value

                    # Handle hidden inputs for image/audio/video annotation data
                    if input_field.get('type') == 'hidden':
                        if isinstance(value, str):
                            input_field['value'] = value
                            # Mark this input as server-set to distinguish from browser-cached values
                            input_field['data-server-set'] = 'true'
                            logger.debug(f"Set hidden input {name} value (length: {len(value)}) with server-set flag")

                    # Handle select elements - set the 'selected' attribute on matching option
                    if input_field.name == 'select':
                        if isinstance(value, str):
                            # Find the option with the matching value and set it as selected
                            options = input_field.find_all("option", {"value": value})
                            if options:
                                # Clear the placeholder's `selected` rather than
                                # relying on "the last selected option wins" to
                                # override it.
                                for other in input_field.find_all("option"):
                                    if other.has_attr("selected"):
                                        del other["selected"]
                                options[0]["selected"] = "selected"
                                logger.debug("Set select %s from the saved answer", name)
                            else:
                                logger.debug("No option matches the saved answer for select %s", name)

                    if False:
                        # If it's not a text area, let's see if this is the button
                        # that was checked, and if so mark it as checked
                        if input_field.name != "textarea" and input_field.has_attr("value") and input_field.get("value") != value:
                            continue
                        else:
                            input_field["checked"] = True
                            input_field["value"] = value

                        # Set the input value for textarea input
                        #if input_field.name == "textarea" and isinstance(value, str):
                        #    input_field.string = value

                        # Find the right option and set it as selected if the current
                        # annotation schema is a select box
                        if label == "select-one":
                            option = input_field.findChildren("option", {"value": value})[0]
                            option["selected"] = "selected"

    _tick_nothing_boxes(soup, user_state, instance_id)

    # Record which order every ordered scheme's options are shown in, and
    # shuffle the ones configured for it.
    #
    # Recording happens whether or not randomization is on. A fixed order
    # biases every annotator the same way, which INFLATES agreement while
    # biasing the estimate -- so a study that ran without randomization can
    # only be corrected afterwards if we wrote down what was actually shown.
    from potato.server_utils import presentation_order as _order

    shown_orders = _order.orders_for_item(
        config.get('annotation_schemes', []), username, instance_id)
    # Re-read what comes back: an item rendered before is answered against the
    # order it was FIRST shown in, not the one we would derive now.
    shown_orders = _order.record(user_state, instance_id, shown_orders)

    randomized = {
        it['description']: shown_orders.get(it.get('name'))
        for it in config.get('annotation_schemes', [])
        if _order.wants_randomization(it) and shown_orders.get(it.get('name'))
    }
    if randomized:
        # Called ONCE, outside the loop. It used to sit inside it, so the soup
        # was re-shuffled once per configured scheme with a partially-built
        # name list -- and with a seed from the builtin hash(), which is salted
        # per process, so the order changed on every server restart.
        soup = randomize_options(soup, randomized)

    # If the admin has turned on AI hints, add them to the page
    soup = add_ai_hints(soup, instance_id)
    # span_units: this item's units for each span scheme that snaps to them.
    from potato.server_utils.span_units import mark_span_units
    mark_span_units(soup, config, item_data)
    # click_reveal: this item's image URL on each such scheme.
    from potato.server_utils.schemas.click_reveal import mark_click_reveal
    mark_click_reveal(soup, config, item_data)
    from potato.server_utils.schemas.tap_along import mark_tap_along
    mark_tap_along(soup, config, item_data)
    from potato.server_utils.schemas.cursor_reveal import mark_cursor_reveal
    mark_cursor_reveal(soup, config, item_data)
    # pre_annotation: confidence badges, the low-confidence mark and the
    # allow_modification lock on the model's pre-filled answers. On every
    # render of the item, so they are still there when the annotator returns.
    if pre_annotation_data:
        _qc_manager = get_quality_control_manager()
        if _qc_manager is not None:
            _qc_manager.decorate_pre_annotations(soup, pre_annotation_data,
                                                 stored=stored_before_seed)
    mark_arrival_values(soup)
    if collab:
        # A browser restores form fields when a page is reloaded, hidden
        # ones included. On a session page that restored value can be
        # another owner's (a member's own answer, before the item opened to
        # the team) and would be saved as an edit to the team's answer.
        for element in soup.find_all(["input", "textarea", "select"]):
            element["autocomplete"] = "off"

    rendered_html = str(soup)

    # Filter options per instance based on dynamic_options config
    dynamic_option_schemes = [
        s for s in config.get('annotation_schemes', [])
        if s.get('dynamic_options') and s['annotation_type'] in ('radio', 'multiselect', 'select')
    ]
    if dynamic_option_schemes:
        soup = filter_dynamic_options(soup, dynamic_option_schemes, item.get_data())
        rendered_html = str(soup)

    # Populate dynamic multirate options from instance data
    has_dynamic_multirate = any(
        scheme.get('options_from_data')
        for scheme in config.get('annotation_schemes', [])
        if scheme.get('annotation_type') == 'multirate'
    )
    if has_dynamic_multirate:
        from potato.server_utils.schemas.multirate import populate_dynamic_multirate
        rendered_html = populate_dynamic_multirate(rendered_html, item.get_data())

    # Vignette wording per condition: {condition.<factor>} in item text,
    # questions and labels.
    from potato.server_utils.phase_flow import apply_condition_markup
    return apply_condition_markup(rendered_html, potato_conditions)


def _get_inline_judge_prediction(instance_id, item):
    """Return a judge suggestion dict for the inline display, or None.

    Gated by ``judge_alignment.inline.enabled``. Prefers a persisted prediction
    (admin pre-runs the batch); computes on demand only if
    ``judge_alignment.inline.compute_on_demand`` is set. Shape mirrors solo
    mode's ``llm_prediction``: {label, confidence, reasoning, schema,
    prompt_version, running}.
    """
    ja = config.get("judge_alignment", {}) or {}
    inline = ja.get("inline", {}) or {}
    if not inline.get("enabled"):
        return None
    try:
        from potato.server_utils import judge_alignment as ja_mod
        schemas = ja_mod.judge_scoped_schemas(config)
        # Optional inline schema allow-list.
        allow = set(inline.get("schemas", []) or [])
        if allow:
            schemas = [s for s in schemas if s.get("name") in allow]
        if not schemas:
            return None
        schema_info = schemas[0]
        schema_name = schema_info.get("name")

        # 1) persisted prediction for this schema's latest prompt version.
        # The overall latest belongs to one schema (the hash includes the
        # schema name), so the others never found a verdict to show.
        preds = ja_mod.load_predictions(config)
        version = ja_mod.latest_prompt_version(config, schema_name)
        pred = (preds.get(version, {}) or {}).get(f"{instance_id}::{schema_name}") if version else None

        # 2) optional on-demand compute
        if pred is None and inline.get("compute_on_demand"):
            from potato.ai.judge import JudgeService
            svc = JudgeService(config)
            jp = svc.judge_instance(instance_id, schema_info, item.get_text())
            if jp is not None:
                ja_mod.save_prediction(config, jp)
                pred = jp.to_dict()

        if not pred:
            return None

        running = ja_mod.running_agreement(config, schema_name)
        return {
            "label": pred.get("predicted_label"),
            "confidence": pred.get("confidence", 0.0),
            "reasoning": pred.get("reasoning", ""),
            "schema": schema_name,
            "prompt_version": pred.get("prompt_version", ""),
            "running": running,
        }
    except Exception as e:
        logger.warning(f"Inline judge prediction failed for {instance_id}: {e}")
        return None


def _get_triage_info(item):
    """Return a triage badge dict for the inline display, or None.

    Gated by ``triage.show_badge`` (default true when triage is enabled). Reads
    the priority/reason stored on the item's metadata by the triage scorer at
    load/ingestion time. Only returns something when the item carries a reason
    (i.e. a rule flagged it), so unflagged items show no banner.
    """
    triage_cfg = config.get("triage", {}) or {}
    if not triage_cfg.get("enabled"):
        return None
    if not triage_cfg.get("show_badge", True):
        return None
    try:
        reason = item.get_metadata("triage_reason")
        if not reason:
            return None
        return {
            "reason": reason,
            "rule": item.get_metadata("triage_rule"),
            "priority": item.get_metadata("triage_priority"),
        }
    except Exception as e:
        logger.warning(f"Triage info failed for {item.get_id()}: {e}")
        return None


def get_label_suggestions(item, config, schema_content_to_prefill) -> set[SuggestedResponse]:

    label_suggestions_json = set()
    if 'label_suggestions' in item.get_data():
        suggestions = item.get_data()['label_suggestions']
        for schema in config['annotation_schemes']:
            if schema['name'] not in suggestions:
                continue
            suggested_labels = suggestions[schema['name']]
            if type(suggested_labels) == str:
                suggested_labels = [suggested_labels]
            elif type(suggested_labels) == list:
                suggested_labels = suggested_labels
            else:
                logger.warning("Unsupported suggested label type %s, please check your input data" % type(suggested_labels))
                continue

            if not schema.get('label_suggestions') in ['highlight', 'prefill']:
                logger.warning('The style of suggested labels is not defined, please check your configuration file.')
                continue

            label_suggestion = schema['label_suggestions']
            for s in suggested_labels:
                if label_suggestion == 'highlight':
                        #bad suggestion -- TODO make chance configurable
                        if random.randrange(0, 3) == 2:
                            # A name, not the label entry: a dict label here
                            # put the whole dict into the suggestion.
                            from potato.server_utils.presentation_order import label_names
                            label_suggestions_json.add(SuggestedResponse(schema['name'], random.choice(label_names(schema))))
                            continue

                        label_suggestions_json.add(SuggestedResponse(schema['name'], s))
                elif label_suggestion == 'prefill':
                        schema_content_to_prefill.append({'name':schema['name'], 'label':s})
    return label_suggestions_json

def add_ai_hints(soup: BeautifulSoup, instance_id: str) -> BeautifulSoup:
    """
    Adds AI-generated hints to the page, if enabled. This is a hook for adding hints to the
    page based on the instance that the user is currently annotating.
    """

    return soup

# Shea: a function to get some suggestions from AI
def ai_hints(text: str) -> str:
    """
    Returns the AI hints for the given instance.
    """
    import requests
    logger.debug(f"AI hints text: {text}")
    schemes = config.get("annotation_schemes", [])
    if not schemes:
        logger.warning("Cannot generate AI hints: no annotation_schemes configured")
        return ""
    description = schemes[0].get("description", "")
    annotation_type = schemes[0].get("annotation_type", "")
    logger.debug(f"AI hints description: {description}")
    prompt = f'''You are assisting a user with an annotation task. Here is the annotation instruction: {description}
    Here is the annotation task type: {annotation_type}
    Here is the sentence (or item) to annotate: {text}
    Based on the instruction, task type, and the given sentence, generate a short, helpful hint that guides the user on how to approach this annotation.
    Also, give a short reason of your answer and the relevant part(keyword or text).
    The hint should not provide the label or answer directly, but should highlight what the user might consider or look for.'''

    try:
        response = requests.post(
            'http://localhost:11434/api/generate',
            json={
                # 'model': 'llama3.2',
                'model': 'qwen3:0.6b',
                'prompt': prompt,
                'stream': False
            },
            timeout=5  # Add timeout to prevent hanging
        )
        result = response.json()['response']
        logger.debug(f"AI hints response: {result}")
        return result
    except requests.exceptions.ConnectionError:
        logger.warning("AI hints service not available (Ollama not running)")
        return "AI hints are currently unavailable. Please proceed with manual annotation."
    except requests.exceptions.Timeout:
        logger.warning("AI hints service timeout")
        return "AI hints service is slow to respond. Please proceed with manual annotation."
    except Exception as e:
        logger.error(f"Error getting AI hints: {e}")
        return "AI hints are currently unavailable. Please proceed with manual annotation."



def render_page_with_annotations_WEIRD(username):
    """
    Renders the annotation page with the current instance and any existing annotations.
    """
    user_state = get_user_state(username)
    instance_id = user_state.get_current_instance_id()

    # Get the annotations for this instance
    annotations = get_annotations_for_user_on(username, instance_id)
    span_annotations = get_span_annotations_for_user_on(username, instance_id)

    # Get the instance data
    item = get_item_state_manager().get_item(instance_id)
    item_data = item.get_data()

    # Get the HTML template
    phase, page = user_state.get_current_phase_and_page()
    html_fname = get_user_state_manager().get_phase_html_fname(phase, page)

    # Get user progress information
    progress = user_state.get_progress()

    # Get UI configuration from config
    ui_config = config.get("ui", {})

    # Add layout configuration to ui_config for JavaScript access
    if config.get("layout"):
        ui_config = dict(ui_config)  # Make a copy to avoid modifying the original
        ui_config["layout"] = config["layout"]

    return render_template(
        html_fname,
        instance_id=instance_id,
        instance_data=item_data,
        instance_record=item_data,
        annotations=annotations,
        span_annotations=span_annotations,
        progress=progress,
        username=username,
        ui_config=ui_config,
        annotation_codebook_url=_sanitize_codebook_url(config.get("annotation_codebook_url", "")),
    )

def _apply_pairwise_order(instance_data, user_state, username, instance_id):
    """
    Permute a pairwise scheme's candidate list, and record where each came from.

    The record is a list of SOURCE INDICES, not label names: the candidates are
    per-item text, so "this annotator saw the item that was second in the data
    first" is the only fact an analyst can condition on afterwards.

    Reuses an order already recorded for this item rather than deriving a fresh
    one, so a reload shows the same arrangement -- an annotator shown a
    different pairing on every visit is being asked a different question each
    time.
    """
    from potato.server_utils import presentation_order as _order

    # One order per items_key. Every pairwise scheme that reads the field sees
    # the one list on the page, so it is permuted once and the same order is
    # recorded for each of them, randomized or not. Permuting per scheme
    # showed the composition of their swaps while each recorded only its own.
    pairwise = [s for s in config.get('annotation_schemes', []) or []
                if s.get("name") and (s.get("annotation_type") or "") in _order.DATA_DRIVEN_TYPES]

    def _ints(order):
        try:
            return [int(i) for i in order]
        except (TypeError, ValueError):
            return None

    orders: dict = {}
    for scheme in pairwise:
        items_key = scheme.get("items_key", "text")
        if items_key in orders:
            continue
        order = _order.item_order(scheme, instance_data, username, instance_id)
        if not order:
            continue
        name = scheme["name"]
        recorded = _ints(_order.record(user_state, instance_id, {name: order}).get(name) or [])
        orders[items_key] = recorded if recorded and len(recorded) == len(order) else order

    for scheme in pairwise:
        items_key = scheme.get("items_key", "text")
        if items_key not in orders:
            continue
        name = scheme["name"]
        recorded = _ints(_order.record(user_state, instance_id,
                                       {name: orders[items_key]}).get(name) or [])
        if recorded != orders[items_key]:
            logger.warning(
                "%s/%s was recorded with order %s, but the page shows %s, the "
                "order shared by every scheme on %s; its answers on this item "
                "cannot be put in data order", instance_id, name, recorded,
                orders[items_key], items_key)

    for items_key, order in orders.items():
        items = instance_data.get(items_key)
        if isinstance(items, list) and len(items) == len(order):
            instance_data[items_key] = [items[i] for i in order]


def apply_conjoint_profiles(instance_data, user_state, username, instance_id):
    """
    Put each generated conjoint design into the item data, and record it.

    The design goes in the presentation-order record beside pairwise orders,
    so the choice an annotator made can be read against the profiles they
    were shown, and an item they come back to shows the same cards. Schemes
    with a ``profiles_field`` read their profiles from the item and are left
    alone.
    """
    from potato.server_utils import presentation_order as _order

    for scheme in config.get('annotation_schemes', []) or []:
        name = scheme.get("name")
        profiles = _order.conjoint_profiles(scheme, username, instance_id) if name else None
        if not profiles:
            continue
        recorded = _order.record(user_state, instance_id, {name: profiles}).get(name)
        if isinstance(recorded, list) and recorded and all(isinstance(p, dict) for p in recorded):
            profiles = recorded
        instance_data[_order.CONJOINT_PROFILES_KEY.format(name)] = profiles
    return instance_data


def randomize_options(soup, orders):
    """
    Reorder a scheme's options to match an order decided upstream.

    Args:
        soup: The rendered page.
        orders: ``{legend text: [label names in the order to show]}``, from
            :func:`potato.server_utils.presentation_order.orders_for_item`.

    Three things changed here, each of which had made the feature not work:

    1. **The order is an input, not a decision.** It used to shuffle in place
       with ``random.seed(seed)``. That both reached into the global random
       stream every other caller in the process shares, and left the server
       unable to say what it had shown -- so the order could never be recorded
       and a study could never be corrected for position bias afterwards.
    2. **The seed is stable.** It came from the builtin ``hash()``, which is
       salted per process, so every option set re-ordered on each server
       restart -- an annotator returning to an item was asked a different
       question. It also collapsed to nine distinct values, so annotators
       collided.
    3. **It runs once.** The call sat inside the loop that built its own
       argument, so it re-shuffled the soup once per configured scheme.

    Matching is still by legend text, which is the scheme ``description``,
    because that is what the generated markup carries. Two schemes sharing a
    description are therefore reordered together; that is a pre-existing
    limitation of the markup, not of the ordering.
    """
    if not orders:
        return soup

    fieldsets = soup.find_all('fieldset')
    if not fieldsets:
        logger.debug("No fieldsets found.")
        return soup

    def reorder(nodes, wanted, key):
        """Nodes in `wanted` order; anything unnamed keeps its relative place."""
        by_name = {}
        for node in nodes:
            name = key(node)
            if name is not None:
                by_name.setdefault(name, []).append(node)
        ordered = []
        for name in wanted:
            ordered.extend(by_name.pop(name, []))
        # An option present in the DOM but absent from the recorded order --
        # a dynamic option, or a config edited mid-study. Appending rather
        # than dropping it keeps the annotator able to answer.
        for leftovers in by_name.values():
            ordered.extend(leftovers)
        return ordered

    for fieldset in fieldsets:
        legend = fieldset.find('legend')
        wanted = orders.get(legend.string) if legend else None
        if not wanted:
            continue

        parent_form = fieldset.find_parent('form')
        annotation_type = parent_form.get('data-annotation-type', '') if parent_form else ''

        if annotation_type == 'multirate':
            table = fieldset.find('table')
            if not table:
                logger.debug("Table not found within the fieldset.")
                continue
            _reorder_multirate_items(table, wanted, reorder)

        elif annotation_type == 'radio':
            container = (fieldset.find('div', class_='shadcn-radio-options')
                         or fieldset)
            options = container.find_all('div', class_='shadcn-radio-option',
                                         recursive=False)
            if not options:
                logger.warning(
                    "Randomization asked for on radio %r but no option "
                    "elements were found; the configured order is what was "
                    "shown.", legend.string)
            for div in reorder(options, wanted, _option_label):
                container.append(div)

        elif annotation_type == 'multiselect':
            grid = fieldset.find('div', class_='shadcn-multiselect-grid') or fieldset
            # `shadcn-multiselect-item` is what the generator emits. This
            # looked for `-option`, matched nothing, and reordered nothing --
            # so `option_randomization: true` on a multiselect was inert, and
            # silently so: the order was computed, recorded as the order shown,
            # and then not shown. The recorded orders are wrong for any study
            # that ran with it.
            options = grid.find_all('div', class_='shadcn-multiselect-item',
                                    recursive=False)
            if not options:
                logger.warning(
                    "Randomization asked for on multiselect %r but no option "
                    "elements were found; the configured order is what was "
                    "shown.", legend.string)
            for div in reorder(options, wanted, _option_label):
                grid.append(div)

        elif annotation_type == 'select':
            select_el = fieldset.find('select')
            if not select_el:
                continue
            placeholder = None
            shuffleable = []
            for opt in select_el.find_all('option'):
                if not placeholder and (opt.get('value', '') == ''
                                        or opt.get('disabled') is not None):
                    placeholder = opt
                else:
                    shuffleable.append(opt)
            ordered = reorder(shuffleable, wanted,
                              lambda o: o.get('value') or (o.string or '').strip())
            select_el.clear()
            if placeholder:
                select_el.append(placeholder)
            for opt in ordered:
                select_el.append(opt)
        else:
            logger.debug("Unsupported annotation type for randomization: %s",
                         annotation_type)

    return soup


def _option_label(node):
    """The label name a radio/checkbox option div stands for."""
    field = node.find(['input', 'select', 'textarea'])
    if field is not None:
        for attr in ('label_name', 'value'):
            value = field.get(attr)
            if value:
                return value
    label = node.find('label')
    return label.get_text(strip=True) if label else None


def _reorder_multirate_items(table, wanted, reorder):
    """Put a multirate's items in `wanted` order, slot by slot.

    With ``display_config.num_columns`` above 1 a row holds several items, so
    moving whole rows left the items inside each row in configured order and
    recorded an order the page did not show. Each item is its label cell plus
    one cell per rating (``data-cells-per-item``). The i-th item of `wanted`
    goes into the slot the i-th configured item held, read row by row, or
    column by column for ``arrangement: vertical``, so the layout is kept and
    the reading order is the recorded one.
    """
    rows = table.find_all('tr')[1:]
    try:
        size = int(table.get('data-cells-per-item') or 0)
    except ValueError:
        size = 0
    grid = []
    for row in rows:
        cells = row.find_all('td', recursive=False)
        if size <= 0 or len(cells) % size:
            grid.append([cells])        # older markup: one item per row
        else:
            grid.append([cells[i:i + size] for i in range(0, len(cells), size)])

    def item_name(group):
        for cell in group:
            field = cell.find('input')
            if field is not None:
                return field.get('label_name') or field.get('schema')
        return None

    slots = [(r, c) for r, groups in enumerate(grid) for c, group in enumerate(groups)
             if item_name(group) is not None]
    if table.get('data-arrangement') == 'vertical':
        slots.sort(key=lambda rc: (rc[1], rc[0]))
    ordered = reorder([grid[r][c] for r, c in slots], wanted, item_name)
    for (r, c), group in zip(slots, ordered):
        grid[r][c] = group
    for row in rows:
        for cell in row.find_all('td', recursive=False):
            cell.extract()
    for row, groups in zip(rows, grid):
        for group in groups:
            for cell in group:
                row.append(cell)


def _row_label(row):
    """The option name a multirate row stands for."""
    field = row.find('input')
    if field is not None:
        for attr in ('label_name', 'schema'):
            value = field.get(attr)
            if value:
                return value
    cell = row.find(['th', 'td'])
    return cell.get_text(strip=True) if cell else None


def filter_dynamic_options(soup, schemes, instance_data):
    """
    Filter annotation options per instance based on dynamic_options config.

    Each scheme can specify a `dynamic_options_field` that references a field
    in the instance data containing a list of visible option labels.
    Options not in the list are removed from the DOM.

    Args:
        soup: BeautifulSoup page object
        schemes: List of annotation scheme dicts with dynamic_options enabled
        instance_data: The current instance's data dictionary
    """
    for scheme in schemes:
        field_name = scheme.get('dynamic_options_field', 'visible_labels')
        visible_labels = instance_data.get(field_name)
        if visible_labels is None:
            continue  # No filtering for this instance

        if isinstance(visible_labels, str):
            visible_labels = [visible_labels]

        visible_set = set(visible_labels)
        schema_name = scheme['name']
        annotation_type = scheme['annotation_type']

        # Find the form for this schema
        form = soup.find('form', {'data-schema-name': schema_name})
        if not form:
            form = soup.find('form', id=schema_name)
        if not form:
            continue

        removed = 0
        if annotation_type == 'radio':
            for option_div in form.find_all('div', class_='shadcn-radio-option'):
                input_el = option_div.find('input', type='radio')
                if input_el and input_el.get('value') not in visible_set:
                    option_div.decompose()
                    removed += 1

        elif annotation_type == 'multiselect':
            # `shadcn-multiselect-item`, not `-option`: the class name here did
            # not match the markup, so `dynamic_options` on a multiselect
            # removed nothing. An item naming two of six labels rendered all
            # six, with nothing in the log to say the filter had run.
            for option_div in form.find_all('div', class_='shadcn-multiselect-item'):
                input_el = option_div.find('input', type='checkbox')
                if input_el and input_el.get('value') not in visible_set:
                    option_div.decompose()
                    removed += 1

        elif annotation_type == 'select':
            select_el = form.find('select')
            if select_el:
                for option in select_el.find_all('option'):
                    val = option.get('value', '')
                    # Keep placeholder options (empty value or disabled)
                    if val == '' or option.get('disabled') is not None:
                        continue
                    if val not in visible_set:
                        option.decompose()
                        removed += 1

        if not removed:
            logger.debug(
                "dynamic_options on %r removed nothing: %s names %d label(s) "
                "and every option is in that list.",
                schema_name, field_name, len(visible_set))

    return soup


def get_total_annotations():
    """
    Returns the total number of unique annotations done across all users.
    """
    total = 0
    for username in get_users():
        user_state = get_user_state(username)
        total += user_state.get_annotation_count()

    return total

def update_annotation_state(username, form):
    """
    DEPRECATED: This function is no longer called during navigation.

    Annotations are now saved in real-time via /updateinstance endpoint when users
    interact with checkboxes, radio buttons, etc. This ensures proper timing tracking
    for behavioral data analysis.

    This function is kept for backward compatibility but should not be used in new code.
    Use add_label_annotation() via /updateinstance instead.

    Original purpose: Parses the state of the HTML form (what the user did to the
    instance) and updates the state of the instance's annotations accordingly.
    """

    # Get what the user has already annotated, which might include this instance too
    user_state = get_user_state(username)

    # Jiaxin: the instance_id are changed to the user's local instance cursor
    instance_id = user_state.get_current_instance_id()

    schema_to_label_to_value = defaultdict(dict)

    behavioral_data_dict = {}

    did_change = False
    for key in form:

        # look for behavioral information regarding time, click, ...
        if key[:9] == "behavior_":
            behavioral_data_dict[key[9:]] = form[key]
            continue

        # Look for the marker that indicates an annotation label.
        #
        # NOTE: The span annotation uses radio buttons as well to figure out
        # which label. These inputs are labeled with "span_label" so we can skip
        # them as being actual annotatins (the spans are saved below though).
        if ":::" in key and "span_label" not in key:

            cols = key.split(":::")
            annotation_schema = cols[0]
            annotation_label = cols[1]
            annotation_value = form[key]

            # skip the input when it is an empty string (from a text-box)
            if annotation_value == "":
                continue

            schema_to_label_to_value[annotation_schema][annotation_label] = annotation_value


    # Span annotations are a bit funkier since we're getting raw HTML that
    # we need to post-process on the server side.
    span_annotations = None  # Changed from [] to None to preserve existing spans during navigation
    if "span-annotation" in form:
        span_annotation_html = form["span-annotation"]
        span_text, span_annotations = parse_html_span_annotation(span_annotation_html)

    did_change = user_state.set_annotation(
        instance_id, schema_to_label_to_value, span_annotations, behavioral_data_dict
    )
    # update the behavioral information regarding time only when the annotations are changed
    if did_change:
        # Include keyword highlight state in behavioral data for research tracking
        keyword_state = user_state.get_keyword_highlight_state(instance_id)
        if keyword_state:
            behavioral_data_dict['keyword_highlights_shown'] = keyword_state.get('highlights', [])
        user_state.instance_id_to_behavioral_data[instance_id] = behavioral_data_dict
    return did_change


def get_annotations_for_user_on(username, instance_id):
    """
    Returns the label-based annotations made by this user on the instance.

    Handles two data formats:
    1. Label objects as keys: {Label("schema", "label"): value}
       - Created by add_label_annotation() via /updateinstance endpoint
    2. Nested string dicts: {"schema": {"label": value}}
       - Created by set_annotation() via /annotate navigation
    """
    # Normalize instance_id to string for consistent key lookup
    instance_id = str(instance_id)

    user_state = get_user_state(username)
    logger.debug(f"instance_id: {instance_id}")
    raw_annotations = user_state.get_label_annotations(instance_id)

    # Process the raw annotations into the expected format
    processed_annotations = {}
    for label, value in raw_annotations.items():
        # Check for Label object - the Label class uses 'schema' and 'name' attributes
        # with get_schema() and get_name() getter methods
        if hasattr(label, 'get_schema') and hasattr(label, 'get_name'):
            # Format 1: Label object as key (from add_label_annotation via /updateinstance)
            schema_name = label.get_schema()
            label_name = label.get_name()
            if schema_name not in processed_annotations:
                processed_annotations[schema_name] = {}
            processed_annotations[schema_name][label_name] = value
        elif isinstance(label, str) and isinstance(value, dict):
            # Format 2: Nested dict format {"schema": {"label": value}}
            # (legacy format from set_annotation, kept for backward compatibility)
            schema_name = label
            if schema_name not in processed_annotations:
                processed_annotations[schema_name] = {}
            for label_name, label_value in value.items():
                processed_annotations[schema_name][label_name] = label_value
        else:
            # Unknown format - log and skip
            logger.warning(f"Skipping unknown annotation format: key={label}, value={value}")
            continue

    return processed_annotations


from potato.server_utils.prelabel_values import (  # noqa: E402
    PRELABEL_TYPES as _PRELABEL_TYPES, prelabel_values as _prelabel_values)


def _prelabel_names(predicted_value):
    """
    The label names in a categorical pre-annotation, whatever shape it is in.

    A model that reports confidence writes
    ``[{"label": "positive", "confidence": 0.31}]``, not ``["positive"]`` --
    which is the shape `ai_prelabel` and every importer produce. This used to
    test ``dict in label2value`` and raise ``TypeError: unhashable type:
    'dict'`` from inside the annotation-page render, so the whole page 500'd
    and the annotator saw a stack trace rather than an item.

    Anything with no recognisable name is skipped rather than raising: a
    malformed prediction should cost its own highlight, not the page.
    """
    if isinstance(predicted_value, str):
        return [predicted_value]
    if isinstance(predicted_value, dict):
        predicted_value = [predicted_value]
    if not isinstance(predicted_value, list):
        return []

    names = []
    for entry in predicted_value:
        if isinstance(entry, str):
            names.append(entry)
        elif isinstance(entry, dict):
            name = entry.get('label') or entry.get('name')
            if isinstance(name, str):
                names.append(name)
    return names


def _span_annotations_from_pre_annotations(pre_annotation_data, config):
    """
    Build SpanAnnotation objects out of a span scheme's pre-annotations.

    Every other schema type takes its pre-annotation through the soup walk in
    ``render_page_with_annotations``, which sets an input's value. Spans have
    no such input -- they are markup rendered into the instance text before the
    template ever sees it -- so they need their own path, and without one a
    span scheme silently ignored ``pre_annotation`` entirely.

    Args:
        pre_annotation_data: ``{schema_name: value}`` from
            ``QualityControlManager.extract_pre_annotations``, or None.
        config: The task config, read for which schemes are spans.

    Returns:
        A list of SpanAnnotation, empty when there is nothing to render.
    """
    if not pre_annotation_data:
        return []

    span_schemes = {
        scheme.get("name")
        for scheme in config.get("annotation_schemes", [])
        if scheme.get("annotation_type") == "span"
    }
    if not span_schemes:
        return []

    # A relation, chain or event prediction carries the spans it links,
    # for its scheme's span_schema, with ids its links refer to.
    from potato.server_utils.link_prelabels import predicted_spans
    derived = predicted_spans(pre_annotation_data, config)
    if derived:
        pre_annotation_data = dict(pre_annotation_data)
        for schema_name, linked in derived.items():
            direct = pre_annotation_data.get(schema_name)
            merged = [dict(e) for e in direct if isinstance(e, dict)] \
                if isinstance(direct, list) else []
            known = {(e.get("start"), e.get("end"), e.get("name") or e.get("label")): e
                     for e in merged}
            for span in linked:
                key = (span["start"], span["end"], span["label"])
                if key in known:
                    known[key].setdefault("id", span["id"])
                else:
                    merged.append(span)
            pre_annotation_data[schema_name] = merged

    spans = []
    for schema_name, predicted in pre_annotation_data.items():
        if schema_name not in span_schemes:
            continue
        if isinstance(predicted, str):
            # Accept the JSON-string form for the same reason image
            # pre-annotations do: a data file written by hand often quotes it.
            try:
                predicted = json.loads(predicted)
            except (TypeError, ValueError):
                logger.warning(
                    "Pre-annotation for span schema %s is a string that is not "
                    "JSON; ignoring it", schema_name)
                continue
        if not isinstance(predicted, list):
            logger.warning(
                "Pre-annotation for span schema %s must be a list of span "
                "dicts, got %s", schema_name, type(predicted).__name__)
            continue

        for entry in predicted:
            if not isinstance(entry, dict):
                continue
            try:
                start = int(entry["start"])
                end = int(entry["end"])
            except (KeyError, TypeError, ValueError):
                logger.warning(
                    "Skipping a pre-annotated span on %s with no usable "
                    "start/end: %r", schema_name, entry)
                continue
            name = entry.get("name") or entry.get("label") or ""
            if not name:
                continue
            spans.append(SpanAnnotation(
                schema=schema_name,
                name=name,
                title=entry.get("title") or name,
                start=start,
                end=end,
                id=entry.get("id"),
                target_field=entry.get("target_field"),
                additional_parts=entry.get("additional_parts"),
                # A model can propose a span's attributes (a claim's stance)
                # with the span; the annotator reviews them in the panel.
                # Checked like a save, so the panel never shows a value the
                # scheme does not have.
                attributes=_predicted_span_attributes(config, schema_name, name, entry),
            ))

    return spans


def _predicted_span_attributes(config, schema_name, label, entry):
    """A predicted span's attribute values that fit its scheme, or None."""
    values = entry.get("attributes")
    if not isinstance(values, dict):
        return None
    from potato.server_utils.schemas.object_attributes import (
        clean_values, scheme_definitions)
    scheme = next((s for s in config.get("annotation_schemes", [])
                   if s.get("name") == schema_name), None)
    cleaned, problems = clean_values(scheme_definitions(scheme), label, values)
    if problems:
        logger.warning("Pre-annotated span on %s: left out %s",
                       schema_name, "; ".join(problems))
    return cleaned or None


def get_span_annotations_for_user_on(username, instance_id):
    """
    Returns the span annotations made by this user on the instance.
    """
    logger.debug(f"=== GET_SPAN_ANNOTATIONS_FOR_USER_ON START ===")
    logger.debug(f"Username: {username}")
    logger.debug(f"Instance ID: {instance_id}")

    # Normalize instance_id to string for consistent key lookup
    instance_id = str(instance_id)
    logger.debug(f"Normalized Instance ID: {instance_id}")

    user_state = get_user_state(username)
    logger.debug(f"User state: {user_state}")

    if not user_state:
        logger.warning(f"User state not found for user: {username}")
        return []

    # DEBUG: Check if this instance has any span annotations at all
    if hasattr(user_state, 'instance_id_to_span_to_value'):
        logger.debug(f"User state instance_id_to_span_to_value keys: {list(user_state.instance_id_to_span_to_value.keys())}")

        if instance_id in user_state.instance_id_to_span_to_value:
            instance_spans = user_state.instance_id_to_span_to_value[instance_id]
            logger.debug(f"Spans for instance {instance_id}: {instance_spans}")

            # DEBUG: Show each span in detail
            for span, value in instance_spans.items():
                logger.debug("Span: %s", span)
                if hasattr(span, 'get_schema'):
                    logger.debug(f"  Schema: {span.get_schema()}")
                    logger.debug(f"  Name: {span.get_name()}")
                    logger.debug(f"  Start: {span.get_start()}")
                    logger.debug(f"  End: {span.get_end()}")
                    logger.debug(f"  ID: {span.get_id()}")
        else:
            logger.debug(f"No spans found for instance {instance_id}")

    span_annotations_dict = user_state.get_span_annotations(instance_id)
    logger.debug(f"Raw span annotations from user state: {span_annotations_dict}")

    # Convert dictionary to list of SpanAnnotation objects
    span_annotations = list(span_annotations_dict.keys()) if span_annotations_dict else []
    logger.debug(f"Converted to list: {span_annotations}")

    # Log details of each span
    for span in span_annotations:
        logger.debug(f"[DEBUG SPAN] schema={span.get_schema()} label={span.get_name()} start={span.get_start()} end={span.get_end()} id={span.get_id()}")

    logger.debug(f"=== GET_SPAN_ANNOTATIONS_FOR_USER_ON END ===")
    return span_annotations

def parse_html_span_annotation(html):
    """
    Parses the HTML for span annotations and returns the text and a list of spans.
    """
    soup = BeautifulSoup(html, "html.parser")
    spans = []
    for span in soup.find_all("span", {"data-annotation": True}):
        spans.append({
            "text": span.get_text(),
            "label": span["data-label"],
            "start": int(span["data-start"]),
            "end": int(span["data-end"])
        })
    return soup.get_text(), spans

def validate_annotation(annotation):
    """
    Validates that the annotation is properly formatted.
    """
    # Simple validation for now - can be expanded as needed
    return isinstance(annotation, dict)

# Configure the Flask application
def _langfuse_poller_for(flask_app, source):
    """A LangfusePoller for one `trace_ingestion.sources` entry, not yet started.

    The poller runs on its own thread, and _inject_trace reads the app's
    config, so each trace is injected inside an app context. It used to be
    started with no callback at all, so every trace it fetched was dropped.
    """
    from potato.routes_trace_ingestion import _inject_trace
    from potato.trace_ingestion.langfuse_poller import LangfusePoller

    def _inject_langfuse_trace(trace):
        with flask_app.app_context():
            return _inject_trace(trace)

    def _already_ingested(item_id):
        try:
            return get_item_state_manager().has_item(item_id)
        except Exception:  # noqa: BLE001 - not loaded yet: not known
            return False

    return LangfusePoller(
        api_url=source.get("api_url", "https://cloud.langfuse.com"),
        public_key=source.get("public_key", ""),
        secret_key=source.get("secret_key", source.get("api_key", "")),
        poll_interval=source.get("poll_interval", 30),
        lookback_hours=float(source.get("lookback_hours", 24)),
        settle_seconds=float(source.get("settle_seconds", 30)),
        max_trace_seconds=float(source.get("max_trace_seconds", 3600)),
        on_trace=_inject_langfuse_trace,
        is_known=_already_ingested,
    )


def configure_app(flask_app):
    """
    Configure the Flask application instance

    Args:
        flask_app: The Flask application instance

    Returns:
        The configured Flask application instance
    """

    global app
    app = flask_app

    # Continuous off-host backup (HuggingFace Dataset, S3), when configured. Started here
    # rather than in run_server() so it runs on the WSGI factory path too --
    # which is every container, and precisely where an ephemeral filesystem
    # makes it the only copy of the data.
    from potato.server_utils.backup import start_backups
    start_backups(config)

    # Set application configuration
    from potato.server_utils.session_config import configure_session
    configure_session(app, config)

    # Configure routes from the routes module. By its package name: the bare
    # `from routes import` loaded potato/routes.py a second time as a module
    # called `routes`, so anything that later imported `potato.routes` ran the
    # file's @app.route decorators again with different function objects, and
    # Flask refused with "overwriting an existing endpoint function: home".
    # It also left the served handlers in a module nothing else imported, so
    # a monkeypatch or a lazy import of `potato.routes` reached a copy that
    # was never configured.
    # Function-level on purpose: routes.py imports this module at its top, and
    # its decorators must run after create_app() has rebound `app`.
    from potato.routes import configure_routes  # noqa: cross-import
    configure_routes(app, config)

    # Conditionally register web agent blueprints only when needed
    _register_web_agent_blueprints_if_needed(app, config)

    return app


def _agent_proxy_enabled(config) -> bool:
    """Whether the agent proxy should be wired up.

    Present unless explicitly switched off, so `enabled: false` turns it off
    without deleting the block -- which is what that key means everywhere else.
    """
    block = config.get("agent_proxy")
    if not isinstance(block, dict):
        return bool(block)
    return block.get("enabled", True) is not False


def _preflight_coding_agent_sandbox(config):
    """Check the configured agent sandbox is usable, and say what it is.

    Raises on an unusable sandbox instead of starting: a server that accepts
    annotators while unable to contain their tool calls is worse than one that
    refuses to boot with an actionable message.
    """
    from potato.sandbox import SandboxSettings, preflight, startup_report

    settings = SandboxSettings.from_config(config.get("live_coding_agent", {}))

    # claude_sdk refuses an isolated sandbox when a session starts (Claude
    # Code's own tools run on the host); say so at boot instead of at the
    # first Start Agent.
    backend_type = str((config.get("live_coding_agent") or {}).get("backend_type") or "")
    if backend_type == "claude_sdk" and settings.is_isolated_mode():
        raise RuntimeError(
            "live_coding_agent.backend_type: claude_sdk runs Claude Code's own tools on "
            "the host, outside the %r sandbox. Use sandbox_mode: trusted (with "
            "acknowledge_untrusted_code_execution: true), or another backend such as "
            "anthropic_tool_use, whose tool calls run inside the sandbox." % settings.mode)

    from potato.sandbox.settings import working_dir_problem
    problem = working_dir_problem(
        (config.get("live_coding_agent") or {}).get("working_dir", "."), config)
    if problem:
        raise RuntimeError(problem)

    reason = preflight(settings)
    if reason:
        raise RuntimeError(
            "Live coding agent sandbox is not usable: %s" % reason
        )

    for line in startup_report(settings).split("\n"):
        if settings.is_isolated_mode():
            logger.info(line)
        else:
            logger.warning(line)

    if settings.mode == "container":
        # A previous crash leaves one container per session with nothing left
        # running to reap it.
        from potato.sandbox.container import sweep_orphaned_containers
        swept = sweep_orphaned_containers(settings.container_cli)
        if swept:
            logger.info("Swept %d orphaned sandbox container(s)", swept)


def _register_web_agent_blueprints_if_needed(flask_app, config):
    """Register web agent blueprints only if web_agent display types are configured."""
    needs_web_agent = False
    instance_display = config.get("instance_display", {})
    fields = instance_display.get("fields", [])
    for field in fields:
        if isinstance(field, dict):
            field_type = field.get("type", "")
            if field_type in ("web_agent_trace", "web_agent_recorder"):
                needs_web_agent = True
                break

    if needs_web_agent:
        from potato.routes_web_agent import web_agent_bp
        from potato.web_proxy import web_proxy_bp
        flask_app.register_blueprint(web_agent_bp)
        flask_app.register_blueprint(web_proxy_bp)
        logger.info("Registered web agent blueprints (web_agent_trace/recorder display type detected)")

    # Check for live_agent display type
    needs_live_agent = False
    for field in fields:
        if isinstance(field, dict) and field.get("type") == "live_agent":
            needs_live_agent = True
            break

    if needs_live_agent:
        from potato.routes_live_agent import live_agent_bp
        flask_app.register_blueprint(live_agent_bp)
        # Store live_agent config on the app for route access
        live_agent_config = config.get("live_agent", {})
        flask_app.config["live_agent"] = live_agent_config
        flask_app.config["live_agent_enabled"] = True
        logger.info("Registered live agent blueprint (live_agent display type detected)")

        # Register cleanup on app shutdown
        import atexit
        def _cleanup_agent_sessions():
            try:
                from potato.agent_runner_manager import AgentRunnerManager
                AgentRunnerManager.clear_instance()
            except Exception as e:
                logger.warning(f"Failed to clean up agent sessions: {e}")
        atexit.register(_cleanup_agent_sessions)

    # Check for live_coding_agent display type
    needs_live_coding_agent = False
    for field in fields:
        if isinstance(field, dict) and field.get("type") == "live_coding_agent":
            needs_live_coding_agent = True
            break

    if needs_live_coding_agent:
        from potato.routes_live_coding_agent import live_coding_agent_bp
        flask_app.register_blueprint(live_coding_agent_bp)
        flask_app.config["live_coding_agent_enabled"] = True
        logger.info("Registered live coding agent blueprint (live_coding_agent display type detected)")

        # Annotators can edit and execute tool calls through this blueprint, so
        # the sandbox is the security boundary. Validate it now rather than at
        # the first tool call, which would strand an annotator mid-task.
        _preflight_coding_agent_sandbox(config)

        # Build the manager HERE, at boot, on the main thread.
        #
        # It installs a SIGTERM handler so a stopped server releases its
        # containers, and a signal handler can only be installed from the main
        # thread. Every other construction site is inside a route handler --
        # `_get_manager()` in routes_live_coding_agent -- so the first
        # construction was always on a worker thread, the main-thread guard
        # always fired, and the handler was never installed at all. Correct
        # code at the wrong install site: SIGINT released and SIGTERM leaked,
        # which is every way of stopping a server except Ctrl-C.
        from potato.coding_agent_runner_manager import CodingAgentRunnerManager
        CodingAgentRunnerManager.get_instance()

        import atexit
        def _cleanup_coding_agent_sessions():
            try:
                CodingAgentRunnerManager.clear_instance()
            except Exception as e:
                logger.warning(f"Failed to clean up coding agent sessions: {e}")
        atexit.register(_cleanup_coding_agent_sessions)

    # Authenticity posts are written to disk at most once a minute
    # (potato/authenticity.py); write what is held in memory when the server
    # stops. Here, at boot, because SIGTERM handlers need the main thread.
    try:
        from potato.server_utils.config_module import get_authenticity_config
        if get_authenticity_config(config).get("enabled"):
            from potato.authenticity import install_shutdown_flush
            install_shutdown_flush(
                lambda user_id: get_user_state_manager().save_user_state(user_id))
    except Exception as e:  # noqa: BLE001 - never block boot on this
        logger.warning("Could not install the authenticity shutdown flush: %s", e)

    # Check for trace_ingestion config
    trace_ingestion_config = config.get("trace_ingestion", {})
    if trace_ingestion_config.get("enabled", False):
        from potato.routes_trace_ingestion import trace_ingestion_bp
        flask_app.register_blueprint(trace_ingestion_bp)
        flask_app.config["trace_ingestion"] = trace_ingestion_config
        if not trace_ingestion_config.get("api_key"):
            if trace_ingestion_config.get("allow_unauthenticated"):
                logger.warning(
                    "trace_ingestion is enabled with allow_unauthenticated: true and no "
                    "api_key -- /api/traces/webhook accepts writes from anyone who can "
                    "reach this server."
                )
            else:
                logger.warning(
                    "trace_ingestion is enabled but no api_key is set, so the webhook "
                    "endpoints will reject every request. Set trace_ingestion.api_key, "
                    "or trace_ingestion.allow_unauthenticated: true to accept anonymous "
                    "posts."
                )
        logger.info("Registered trace ingestion blueprint")

        # Start Langfuse poller if configured. Guard against `sources:` being
        # present-but-null in YAML (e.g. when all entries are commented out),
        # which yields None rather than an empty list.
        sources = trace_ingestion_config.get("sources") or []
        for source in sources:
            if source.get("type") == "langfuse":
                poller = _langfuse_poller_for(flask_app, source)
                poller.start()
                logger.info(f"Started Langfuse poller (interval={source.get('poll_interval', 30)}s)")

                import atexit
                atexit.register(poller.stop)

    # Live database ingestion: background cursor pollers for data_sources
    # entries with live_ingestion.enabled. Started here in configure_app() —
    # the single chokepoint called by create_app() on BOTH the live `start`
    # path and the WSGI factory path — so pollers run regardless of launch
    # mode. (The directory watcher, started from run_server(), does not have
    # that parity; do not copy its placement.)
    #
    # Ordering matters twice over. This point is after load_all_data(), so the
    # manager exists and the initial catch-up read has already seeded the
    # cursor — polling before that would race the initial load. It is also
    # after load_user_data(), which rebuilds ism.instance_annotators by
    # iterating instance_id_to_instance; a poll thread mutating that dict
    # mid-rebuild yields a nondeterministic map that adjudication reads.
    if _has_live_ingestion_source(config):
        _start_live_ingestion(config)

    # Datasets / Experiments. Registered here in configure_app() — the single
    # chokepoint called by create_app() on BOTH the live `start` path and the
    # WSGI factory path — so the route exists regardless of how the server is
    # launched (see project_route_dual_registration).
    if config.get("datasets", {}).get("enabled", False):
        from potato.eval_datasets import init_datasets_manager, get_datasets_manager
        from potato.eval_datasets.routes import datasets_bp
        from potato.eval_datasets.eval_admin import eval_admin_bp
        if get_datasets_manager() is None:
            init_datasets_manager(config)
        if "datasets" not in flask_app.blueprints:
            flask_app.register_blueprint(datasets_bp)
        if "eval_admin" not in flask_app.blueprints:
            flask_app.register_blueprint(eval_admin_bp)
        logger.info("Registered datasets/experiments + eval-admin blueprints")

    # Automation rules engine (Phase 4): closes the production->eval loop by
    # running filter->sample->actions over every item entering Potato.
    if config.get("automation", {}).get("enabled", False):
        from potato.automation import init_automation_manager, get_automation_manager
        from potato.automation.routes import automation_bp
        if get_automation_manager() is None:
            init_automation_manager(config)
        if "automation" not in flask_app.blueprints:
            flask_app.register_blueprint(automation_bp)
        import atexit
        atexit.register(lambda: (get_automation_manager() and get_automation_manager().shutdown()))
        logger.info("Registered automation-rules blueprint")

    # MCP control surface. Config-gated like the blueprints below, and with an
    # extra refusal: register_mcp_routes() declines under debug: true unless
    # mcp.allow_debug is set, because debug opens admin pages without a key
    # to requests from this machine, tunnels and proxies on it included.
    try:
        from potato.mcp_server.routes import register_mcp_routes

        register_mcp_routes(flask_app, config)
    except Exception as e:
        logger.warning("Could not register the MCP control surface: %s", e)

    # Semantic curation (Catalog): embedding index + similarity search + slices.
    if config.get("curation", {}).get("enabled", False):
        from potato.curation import init_curation_manager, get_curation_manager
        from potato.curation.routes import curation_bp
        if get_curation_manager() is None:
            init_curation_manager(config)
        if "curation" not in flask_app.blueprints:
            flask_app.register_blueprint(curation_bp)
        logger.info("Registered semantic-curation (catalog) blueprint")

    # Model training and the retrain loop. Off unless asked for: it spawns
    # subprocesses and writes model artifacts, neither of which a project that
    # has not opted in should get.
    if config.get("model_training", {}).get("enabled", False):
        from potato.training.manager import (get_training_manager,
                                             init_training_manager)
        from potato.training.protocol import training_api_bp
        from potato.training.routes import training_bp
        if get_training_manager() is None:
            init_training_manager(config)
        if "training" not in flask_app.blueprints:
            flask_app.register_blueprint(training_bp)
        # The agent protocol. Token-authenticated, so it sits under /api/ with
        # no session; see potato/training/protocol.py.
        if "training_api" not in flask_app.blueprints:
            flask_app.register_blueprint(training_api_bp)
        logger.info("Registered model-training blueprint")

    # Dataset publishing (HuggingFace / Zenodo / local archive). Always on for
    # admins — packaging a dataset needs no per-project config, and the manager
    # only does work when the wizard is used.
    try:
        from potato.publish.manager import get_publish_manager, init_publish_manager
        from potato.publish.routes import publish_bp
        if get_publish_manager() is None:
            init_publish_manager(config)
        if "publish" not in flask_app.blueprints:
            flask_app.register_blueprint(publish_bp)
        logger.info("Registered dataset-publishing blueprint")
    except Exception as e:
        logger.warning("Could not register dataset-publishing blueprint: %s", e)

    # Multi-model arena: fan a prompt out to N providers side by side.
    if config.get("arena", {}).get("enabled", False):
        from potato.arena import init_arena_manager, get_arena_manager
        from potato.arena.routes import arena_bp
        if get_arena_manager() is None:
            init_arena_manager(config)
        if "arena" not in flask_app.blueprints:
            flask_app.register_blueprint(arena_bp)
        logger.info("Registered model-arena blueprint")

    # Multi-document event annotation: cross-document event registry (import-light,
    # safe at boot) + optional corpus map (ML, lazy). The event registry powers the
    # multi_document_event schema; the corpus map adds the 2D navigation surface.
    if config.get("event_template", {}).get("enabled", False) or config.get("corpus_map", {}).get("enabled", False):
        from potato.event_registry import (
            init_event_registry_manager,
            get_event_registry_manager,
        )
        from potato.event_registry.routes import event_registry_bp
        if get_event_registry_manager() is None:
            init_event_registry_manager(config)
        if "event_registry" not in flask_app.blueprints:
            flask_app.register_blueprint(event_registry_bp)
        logger.info("Registered cross-document event-registry blueprint")

    # Corpus map: 2D cluster-map navigation surface for multi-document tasks.
    # The heavy embed/cluster/UMAP build runs lazily in a background thread so it
    # never blocks boot; the annotator page polls /corpus/api/build_status.
    if config.get("corpus_map", {}).get("enabled", False):
        from potato.corpus_map import init_corpus_map_manager, get_corpus_map_manager
        from potato.corpus_map.routes import corpus_map_bp
        if get_corpus_map_manager() is None:
            init_corpus_map_manager(config)
        if "corpus_map" not in flask_app.blueprints:
            flask_app.register_blueprint(corpus_map_bp)
        _cm = get_corpus_map_manager()
        if _cm and _cm.build_on_start and not _cm.is_built():
            import threading as _threading
            _threading.Thread(target=lambda: _cm.build(force=False), daemon=True).start()
            logger.info("Corpus map build started in background")
        logger.info("Registered corpus-map blueprint")

# Function to create and initialize the Flask application
def _init_oauth_on_app(flask_app):
    """Register the configured OAuth providers on *flask_app*.

    Lives in create_app() rather than run_server() so a container (gunicorn
    on the create_app factory) registers them too. When it ran only from
    run_server(), a deployed OAuth study logged "OAuth not initialized" and
    /auth/login/<provider> answered 404.
    """
    if (config.get("authentication") or {}).get("method", "in_memory") != "oauth":
        return
    try:
        authenticator = UserAuthenticator.get_instance()
    except Exception:
        return
    oauth_backend = authenticator.get_oauth_backend()
    if oauth_backend:
        oauth_backend.init_oauth(flask_app)
        logger.info("OAuth providers initialized with Flask app")


def create_app(config_file=None):
    """
    Create and configure the Flask application.

    When *config_file* is provided (e.g. from a gunicorn factory call like
    ``gunicorn "potato.flask_server:create_app('config.yaml')"``), this
    function also performs the full server initialization (config loading,
    state managers, data loading, etc.) that ``run_server()`` normally does.
    This makes it compatible with WSGI servers that use the factory pattern.

    Args:
        config_file: Optional path to a YAML config file.  When provided,
            ``init_config`` and ``_initialize_from_config`` are called
            automatically so the app is ready to serve requests.

    Returns:
        The configured Flask application instance
    """
    # REBINDS the module global. `potato/routes.py` registers 159 handlers with
    # module-level `@app.route` decorators against this name, so which app they
    # land on depends on when routes is first imported.
    #
    # The invariant that follows: **`potato.routes` must be imported before any
    # app returned by create_app() handles its first request.** Flask refuses a
    # `route` call on an app that has already served, and the message it raises
    # names nothing about Potato:
    #
    #     AssertionError: The setup method 'route' can no longer be called on
    #     the application. It has already handled its first request.
    #
    # The normal path satisfies this below, where `from routes import
    # configure_routes` runs before anything serves. Anything that imports
    # potato.routes lazily -- a plugin, a test that builds an app first -- can
    # violate it, and `pytest tests/unit/test_proxy_prefix_static_urls.py
    # tests/unit/test_qa_bugfix_regressions.py` is a two-file reproduction.
    # tests/unit/test_routes_import_order.py pins the normal path.
    global app

    # If a config file was provided, perform full initialization first.
    # This is the code path used by gunicorn / WSGI factory calls.
    if config_file is not None:
        _initialize_from_config(config_file)
        if config.get("debug"):
            # run_server() says this at boot; the factory (gunicorn, every
            # container) said nothing, though it serves other machines.
            logger.warning(
                "debug is on. Debug phases (and the shared debug_user they "
                "sign in) apply to anyone who can connect. Admin pages open "
                "without a key only for requests from this machine with no "
                "proxy forwarding header; other machines need the admin API "
                "key. Turn debug off for a deployed server.")

    # Initialize the app with explicit static folder configuration
    static_folder = os.path.join(cur_program_dir, 'static')
    app = Flask(__name__, static_folder=static_folder)
    _apply_url_prefix_from_env(app)
    _apply_proxy_fix_from_env(app)
    # The idle-session gate is decorated onto the import-time app, which this
    # rebinding discards; without this line no served app ever timed a
    # session out, whatever session_timeout_minutes said.
    app.before_request(before_request)

    # Configure Jinja2 to look in both main templates and generated templates directories
    real_templates_dir = os.path.join(cur_program_dir, 'templates')
    # Not necessarily inside the package: an ordinary (non-editable) install
    # leaves site-packages read-only for the serving user, so this may resolve
    # to a writable directory elsewhere. The generator uses the same resolver,
    # which is what keeps the two in agreement.
    from potato.server_utils.generated_templates import (
        resolve_generated_templates_dir)
    generated_templates_dir = resolve_generated_templates_dir(real_templates_dir)

    # Add the generated directory to the template search path
    from jinja2 import ChoiceLoader, FileSystemLoader
    app.jinja_loader = ChoiceLoader([
        FileSystemLoader(real_templates_dir),
        FileSystemLoader(generated_templates_dir)
    ])

    # Register HTML sanitization filters for XSS protection
    from potato.server_utils.html_sanitizer import register_jinja_filters
    register_jinja_filters(app)

    # Configure the app
    configure_app(app)

    _init_oauth_on_app(app)

    # Add context processor for debug settings and common config values
    @app.context_processor
    def inject_template_context():
        """Inject debug settings and common config values into all templates."""
        from potato.logging_config import is_ui_debug_enabled, is_server_debug_enabled

        # ui_lang_defaults is the shared English source of truth (single
        # definition in server_utils/i18n.py); the whitelist and catalog
        # key-filter derive from it.
        from potato.server_utils.i18n import UI_LANG_DEFAULTS as ui_lang_defaults
        # Resolve ui_lang from English defaults + an optional bundled language
        # catalog (e.g. ui_language: es) + optional inline per-key overrides.
        from potato.server_utils.i18n import resolve_ui_language, ANNOTATION_JS_KEYS
        ui_lang = resolve_ui_language(config.get('ui_language'), ui_lang_defaults)
        from potato.server_utils.theme import resolve_ui_theme

        # Load project-level base CSS if configured
        from potato.server_utils.front_end import load_project_base_css_html, resolve_header_logo_src
        try:
            project_base_css = load_project_base_css_html(config)
        except FileNotFoundError:
            project_base_css = ""
            logger.warning("base_css file configured but not found")

        # Resolve header logo (cached as data URL at startup)
        header_logo_url = resolve_header_logo_src(config)

        return {
            'ui_debug': is_ui_debug_enabled(),
            'server_debug': is_server_debug_enabled(),
            'debug_mode': config.get('debug', False),
            'debug_phase': config.get('debug_phase'),
            # Add common config values needed by templates
            'annotation_task_name': config.get('annotation_task_name', 'Annotation Task'),
            'annotation_codebook_url': _sanitize_codebook_url(config.get('annotation_codebook_url', '')),
            # Multilingual UI strings
            'ui_lang': ui_lang,
            # The subset that annotation.js reads (window.UI_LANG).
            'ui_lang_js': {k: ui_lang[k] for k in ANNOTATION_JS_KEYS},
            # auto | light | dark (server_utils/theme.py); read by
            # _theme_head.html and _theme_toggle.html on annotator pages.
            'ui_theme': resolve_ui_theme(config),
            # Scripts and styles from loaded plugins (potato/plugins.py).
            # Here rather than in the two page-render paths so every page
            # built on the base template gets them.
            'plugin_assets': plugin_assets(config.get('plugins')),
            # Project-level base CSS
            'PROJECT_BASE_CSS': project_base_css,
            # Header logo
            'header_logo_url': header_logo_url,
            # Deployment URL prefix for client-side fetch/beacon/media URLs.
            #
            # Both proxy mechanisms converge on the WSGI SCRIPT_NAME: ProxyFix
            # sets it from X-Forwarded-Prefix, and StaticPrefixMiddleware sets it
            # from POTATO_URL_PREFIX. request.script_root surfaces that value, so
            # it is the single source of truth and works in BOTH modes (including
            # a real WSGI mount). We fall back to the env var defensively. When no
            # proxy is involved script_root is "" and this is a no-op.
            'url_prefix': request.script_root or _normalize_url_prefix(
                os.environ.get("POTATO_URL_PREFIX", "")
            ),
            # Custom footer HTML (e.g., promotional banner for HF Spaces)
            'custom_footer_html': config.get('custom_footer_html', ''),
        }

    return app


def _env_flag_enabled(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _normalize_url_prefix(prefix: str) -> str:
    prefix = (prefix or "").strip().strip("/")
    return f"/{prefix}" if prefix else ""


def _apply_url_prefix_from_env(flask_app):
    """
    Force URL generation to include a deployment prefix when the reverse proxy
    cannot send X-Forwarded-Prefix.

    This is for deployments where nginx exposes Potato at /app1/ and strips
    that prefix before proxying to Flask. Setting POTATO_URL_PREFIX=/app1 makes
    url_for('static', ...) emit /app1/static/... while Flask still receives
    backend paths such as /static/styles.css.
    """
    prefix = _normalize_url_prefix(os.environ.get("POTATO_URL_PREFIX", ""))
    if not prefix:
        return

    class StaticPrefixMiddleware:
        def __init__(self, wrapped_app, script_name):
            self.wrapped_app = wrapped_app
            self.script_name = script_name

        def __call__(self, environ, start_response):
            if not environ.get("SCRIPT_NAME"):
                environ["SCRIPT_NAME"] = self.script_name
            return self.wrapped_app(environ, start_response)

    flask_app.wsgi_app = StaticPrefixMiddleware(flask_app.wsgi_app, prefix)


def _apply_proxy_fix_from_env(flask_app):
    """
    Enable reverse-proxy prefix handling when explicitly requested.

    Deployments mounted below a path such as /round1 need Flask to see the
    forwarded prefix so url_for('static', ...) emits /round1/static/... instead
    of /static/.... Without that, the annotation shell renders but CSS/JS 404s.
    """
    if not _env_flag_enabled("POTATO_PROXY_FIX"):
        return

    from werkzeug.middleware.proxy_fix import ProxyFix

    flask_app.wsgi_app = ProxyFix(
        flask_app.wsgi_app,
        x_for=int(os.environ.get("POTATO_PROXY_FIX_X_FOR", "1")),
        x_proto=int(os.environ.get("POTATO_PROXY_FIX_X_PROTO", "1")),
        x_host=int(os.environ.get("POTATO_PROXY_FIX_X_HOST", "1")),
        x_prefix=int(os.environ.get("POTATO_PROXY_FIX_X_PREFIX", "1")),
    )


def _init_collab_if_enabled(config):
    """Start live collaborative sessions (``collab.enabled``).

    After the item and user stores are loaded: configured teams are set up
    here, which assigns their items to the team users.
    """
    if not (config.get("collab") or {}).get("enabled", False):
        return None
    logger.info("Initializing live collaborative sessions...")
    from potato.collab import init_collab_manager
    manager = init_collab_manager(config)
    if manager is None:
        logger.warning("Live collaborative sessions are disabled; /collab will 404")
    return manager


def _init_rooms_if_enabled(config):
    """Start Multiplayer Rooms, and say so only if they actually started.

    `parse_rooms_config` can turn rooms off after being told to turn them on --
    no radio or likert scheme to vote on, most often -- and returns None.
    Logging "initialized successfully" one line under that warning sends the
    author hunting for a typo in a config that is fine.
    """
    if not config.get("rooms", {}).get("enabled", False):
        return None
    logger.info("Initializing Multiplayer Rooms...")
    from potato.rooms import init_rooms_manager
    manager = init_rooms_manager(config)
    if manager is None:
        logger.warning("Multiplayer Rooms are disabled; /rooms will 404")
    else:
        logger.info("Multiplayer Rooms initialized successfully")
    return manager


def _init_labeling_engine_if_enabled(config):
    """Start the labeling engine and its planner when the config enables it.

    The planner's first pass registers the study's items, has the cascade
    label them and draws the first calibration sample, so it runs on its own
    thread: a large corpus must not hold up the server coming up.
    """
    if not (config.get("labeling_engine") or {}).get("enabled", False):
        return None
    logger.info("Initializing the labeling engine...")
    from potato.labeling_engine.integration.hooks import clear_engine, init_engine
    clear_engine()
    engine = init_engine(config)
    if engine is not None:
        import atexit
        atexit.register(clear_engine)
        logger.info("Labeling engine initialized: %d scheme(s), cascade %s",
                    len(engine.schemes()), ", ".join(engine.cfg.cascade))
    return engine


def _initialize_from_config(config_file):
    """
    Perform full server initialization from a config file path.

    This is used by ``create_app(config_file)`` for WSGI/gunicorn deployments
    where ``run_server()`` is not called.  It mirrors the initialization steps
    in ``run_server()`` but constructs a minimal ``args`` namespace instead of
    parsing sys.argv.
    """
    import types

    # Build a minimal args namespace that init_config expects
    args = types.SimpleNamespace(
        config_file=config_file,
        port=None,
        verbose=False,
        very_verbose=False,
        debug=False,
        debug_log=None,
        debug_phase=None,
        customjs=None,
        customjs_hostname=None,
        persist_sessions=False,
        require_password=None,
        mode="start",
    )

    # Initialize configuration
    init_config(args)

    # Handle require_no_password
    if config.get("require_no_password", False):
        config["require_password"] = False

    # For URL-direct login, disable password requirement
    login_config = config.get("login", {})
    if login_config.get("type") in ["url_direct", "prolific"]:
        config["require_password"] = False

    # Set random seed default
    if "random_seed" not in config:
        config["random_seed"] = 1234

    # Set up logging
    setup_logging(
        verbose=config.get("verbose", False),
        debug=config.get("debug", False),
        debug_log=config.get("debug_log"),
        log_dir=config.get("output_annotation_dir"),
    )

    # Ensure directories exist
    task_dir = config.get("task_dir", ".")
    if not os.path.exists(task_dir):
        os.makedirs(task_dir)

    output_annotation_dir = config.get("output_annotation_dir", "annotation_output")
    if not os.path.exists(output_annotation_dir):
        os.makedirs(output_annotation_dir)

    _restore_backup_before_state_loads(config)

    # Initialize authenticator
    UserAuthenticator.init_from_config(config)

    # Initialize state managers (singletons — safe to call if already initialized)
    init_user_state_manager(config)
    init_item_state_manager(config)

    # Initialize AI support if enabled
    if config.get("ai_support", {}).get("enabled", False):
        init_ai_prompt(config)
        init_dynamic_ai_help()

    # Before the corpus loads: add_item() runs the automation rules per item.
    _init_automation_manager_early(config)

    # Load data
    load_all_data(config)

    # Initialize AI cache after data is loaded
    if config.get("ai_support", {}).get("enabled", False):
        init_ai_cache_manager()

    # Initialize quality control if enabled
    if quality_control_needed(config):
        qc_task_dir = config.get(
            "task_dir", os.path.dirname(config.get("config_file", ""))
        )
        init_quality_control_manager(config, qc_task_dir)
        from potato.assist_holdout import announce_qc_floor
        announce_qc_floor(config)

    # Assistance arms may not be reshuffled once anyone has answered.
    from potato.assist_holdout import check_experiment_record
    check_experiment_record(config)

    # Initialize adjudication if configured
    if config.get("adjudication", {}).get("enabled", False):
        init_adjudication_manager(config)

    # Initialize RBAC + per-cohort schema resolver (always; cheap and lazy-safe)
    from potato.server_utils.rbac import init_rbac_manager
    from potato.server_utils.cohort_schemes import init_cohort_scheme_resolver
    init_rbac_manager(config)
    init_cohort_scheme_resolver(config)

    # Initialize knowledge base manager
    init_kb_manager(config)

    # Initialize WaveformService for audio annotation
    _init_waveform_service(config)

    # Initialize webhook emitter if configured
    if config.get("webhooks", {}).get("enabled", False):
        from potato.webhooks import init_webhook_emitter
        init_webhook_emitter(config)

    # Initialize Solo Mode if enabled (parity with run_server() — the
    # WSGI/gunicorn factory path must initialize it too, otherwise the
    # /solo routes exist but the manager is never created).
    if config.get("solo_mode", {}).get("enabled", False):
        logger.info("Initializing Solo Mode...")
        init_solo_mode_manager(config)
        logger.info("Solo Mode initialized successfully")

    # Initialize QDA Mode if enabled (parity with run_server()).
    if config.get("qda_mode", {}).get("enabled", False):
        logger.info("Initializing QDA Mode...")
        init_qda_mode_manager(config)
        logger.info("QDA Mode initialized successfully")

    # Initialize Boundary Lab if enabled (parity with run_server()).
    if config.get("boundary_probing", {}).get("enabled", False):
        logger.info("Initializing Boundary Lab...")
        from potato.boundary import init_boundary_manager
        init_boundary_manager(config)
        logger.info("Boundary Lab initialized successfully")
    # Initialize Truth Serum if enabled (parity with run_server()).
    if config.get("truth_serum", {}).get("enabled", False):
        logger.info("Initializing Truth Serum...")
        from potato.truth_serum import init_truth_serum_manager
        init_truth_serum_manager(config)
        logger.info("Truth Serum initialized successfully")
    # Initialize Think-Aloud if enabled (parity with run_server()).
    if config.get("thinkaloud", {}).get("enabled", False):
        logger.info("Initializing Think-Aloud...")
        from potato.thinkaloud import init_thinkaloud_manager
        init_thinkaloud_manager(config)
        logger.info("Think-Aloud initialized successfully")
    # Initialize Pocket Mode if enabled (parity with run_server()).
    if config.get("pocket", {}).get("enabled", False):
        logger.info("Initializing Pocket Mode...")
        from potato.pocket.routes import init_pocket
        init_pocket(config)
        logger.info("Pocket Mode initialized successfully")
    # Initialize Psychometrics if enabled (parity with run_server()).
    if config.get("psychometrics", {}).get("enabled", False):
        logger.info("Initializing Psychometrics...")
        from potato.psychometrics import init_psychometrics_manager
        init_psychometrics_manager(config)
        logger.info("Psychometrics initialized successfully")
    # Initialize Multiplayer Rooms if enabled (parity with run_server()).
    _init_rooms_if_enabled(config)
    _init_collab_if_enabled(config)

    # Initialize Judge Calibration if enabled (parity with run_server()).
    if config.get("judge_calibration", {}).get("enabled", False):
        logger.info("Initializing Judge Calibration...")
        from potato.judge_calibration import init_judge_calibration_manager
        init_judge_calibration_manager(config)
        logger.info("Judge Calibration initialized successfully")

    # Initialize the labeling engine if enabled (parity with run_server()).
    _init_labeling_engine_if_enabled(config)

    # Keep ICL prompts restricted to the codebook's current set: a
    # change listener re-syncs live scheme labels on any codebook edit.
    try:
        from potato.codebook.schema_bridge import install_codebook_icl_sync
        install_codebook_icl_sync()
    except Exception as e:
        logger.warning(f"Codebook ICL sync not installed: {e}")

    # Auto-detect cases from item metadata (no-op unless cases enabled
    # or QDA mode is on).
    try:
        from potato.cases import init_cases_from_config
        init_cases_from_config(config)
    except Exception as e:
        logger.warning(f"Cases auto-detect skipped: {e}")

    # Group traces into sessions by session_id/thread_id (no-op unless
    # sessions enabled).
    try:
        from potato.sessions import init_sessions_from_config
        init_sessions_from_config(config)
    except Exception as e:
        logger.warning(f"Sessions auto-detect skipped: {e}")

    # Enroll instances into the review workflow board (no-op unless
    # review_workflow enabled).
    try:
        from potato.review_workflow import init_review_workflow_from_config
        init_review_workflow_from_config(config)
    except Exception as e:
        logger.warning(f"Review workflow init skipped: {e}")

    # Build the universal search index (no-op if search disabled).
    try:
        from potato.search import init_search_from_item_state
        init_search_from_item_state(config)
    except Exception as e:
        logger.warning(f"Search index init skipped: {e}")

    _init_optional_subsystems(config)

    logger.info("Server initialization complete (WSGI factory mode)")


def _init_waveform_service(config: dict) -> None:
    """
    Initialize the WaveformService for audio annotation if the config
    includes audio_annotation schemes.

    Args:
        config: The application configuration dictionary
    """
    # Check if any audio_annotation schemes are configured
    has_audio_annotation = False
    annotation_schemes = config.get('annotation_schemes', [])
    for scheme in annotation_schemes:
        if scheme.get('annotation_type') == 'audio_annotation':
            has_audio_annotation = True
            break

    if not has_audio_annotation:
        logger.debug("No audio_annotation schemes found, skipping WaveformService initialization")
        return

    # Get waveform configuration
    audio_config = config.get('audio_annotation', {})
    task_dir = config.get('task_dir', '.')

    # Default cache directory
    cache_dir = audio_config.get('waveform_cache_dir')
    if not cache_dir:
        cache_dir = os.path.join(task_dir, 'waveform_cache')

    # Make cache_dir absolute if relative
    if not os.path.isabs(cache_dir):
        cache_dir = os.path.join(task_dir, cache_dir)

    # Get other configuration options
    look_ahead = audio_config.get('waveform_look_ahead', 5)
    cache_max_size = audio_config.get('waveform_cache_max_size', 100)
    client_fallback_max_duration = audio_config.get('client_fallback_max_duration', 1800)

    try:
        from potato.server_utils.waveform_service import init_waveform_service, get_waveform_service

        waveform_service = init_waveform_service(
            cache_dir=cache_dir,
            look_ahead=look_ahead,
            cache_max_size=cache_max_size,
            client_fallback_max_duration=client_fallback_max_duration,
            # Local media paths from request bodies resolve inside this.
            task_dir=config.get("task_dir", "."),
        )

        if waveform_service.is_available:
            logger.info(f"WaveformService initialized with audiowaveform tool (cache: {cache_dir})")
        else:
            logger.warning("WaveformService initialized but audiowaveform tool not available. "
                          "Client-side waveform generation will be used as fallback.")

        # Register cleanup handler
        import atexit
        def cleanup_waveform_service():
            service = get_waveform_service()
            if service:
                service.stop_background_precompute()
                logger.info("WaveformService background precompute stopped")
        atexit.register(cleanup_waveform_service)

    except Exception as e:
        logger.error(f"Failed to initialize WaveformService: {e}")
        logger.warning("Audio annotation will use client-side waveform generation only")


def _init_optional_subsystems(config):
    """Start the config-gated subsystems both boot paths need.

    Called by run_server() (`potato start`) and by _initialize_from_config()
    (the create_app factory gunicorn uses, so every container and every
    `potato deploy` target). These blocks used to live only in run_server(),
    so chat, MACE, active learning, ICL labeling, diversity ordering,
    embedding viz, dynamic expertise, the directory watcher and agent
    sessions were never started in a deployment: chat answered 404 "Chat
    support is not enabled" under a sidebar that still rendered.
    tests/unit/test_boot_paths_init_parity.py keeps the two paths together.
    """
    # Initialize chat manager if enabled
    if config.get("chat_support", {}).get("enabled", False):
        logger.info("Initializing Chat Manager...")
        from potato.chat_manager import init_chat_manager
        init_chat_manager(config)
        logger.info("Chat support initialized successfully")

    # Initialize diversity manager if diversity_clustering strategy is used
    # or if diversity_ordering is explicitly enabled
    assignment_strategy = config.get("assignment_strategy", "")
    if isinstance(assignment_strategy, dict):
        assignment_strategy = assignment_strategy.get("name", "")
    diversity_enabled = (
        assignment_strategy == "diversity_clustering" or
        config.get("diversity_ordering", {}).get("enabled", False)
    )
    if diversity_enabled:
        logger.info("Initializing diversity manager...")
        dm = init_diversity_manager(config)
        if dm and dm.enabled:
            # Prefill embeddings for first N items
            _prefill_diversity_embeddings(dm, config)
            logger.info("Diversity manager initialized successfully")

            # Initialize embedding visualization manager (requires diversity manager)
            from potato.embedding_visualization import init_embedding_viz_manager
            viz_manager = init_embedding_viz_manager(config)
            if viz_manager and viz_manager.enabled:
                logger.info("Embedding visualization manager initialized")
            else:
                logger.debug(
                    "Embedding visualization not enabled. "
                    "Install umap-learn: pip install umap-learn"
                )
        else:
            logger.warning(
                "Diversity ordering requested but manager not enabled. "
                "Install sentence-transformers and scikit-learn: "
                "pip install sentence-transformers scikit-learn"
            )

    # Initialize active learning manager if enabled. The manager trains a
    # classifier on annotations in a background thread and reorders the
    # unlabeled pool by query strategy (uncertainty/BADGE/BALD/hybrid). Without
    # this, `assignment_strategy: active_learning` falls back to random order.
    if config.get('active_learning', {}).get('enabled', False):
        try:
            from potato.active_learning_manager import (
                parse_active_learning_config, init_active_learning_manager,
            )
            al_cfg = parse_active_learning_config(config)
            if al_cfg:
                init_active_learning_manager(al_cfg)
                logger.info(
                    "Active learning manager initialized (query_strategy=%s, "
                    "update_frequency=%s, schemas=%s)",
                    al_cfg.query_strategy, al_cfg.update_frequency, al_cfg.schema_names,
                )
        except Exception as e:
            logger.warning(
                "Active learning requested but could not initialize (%s). "
                "Continuing without active-learning reordering.", e
            )

    # Initialize MACE competence estimation if configured
    if config.get('mace', {}).get('enabled', False):
        from potato.mace_manager import init_mace_manager
        init_mace_manager(config)
        logger.info("MACE manager initialized")

    # Initialize agent session manager if agent_proxy is configured
    if _agent_proxy_enabled(config):
        from potato.agent_proxy import init_agent_session_manager
        init_agent_session_manager(config)
        logger.info(f"Agent session manager initialized (proxy type: {config['agent_proxy'].get('type', 'unknown')})")

    # Initialize ExpertiseManager for dynamic category assignment
    category_assignment = config.get('category_assignment', {})
    dynamic_config = category_assignment.get('dynamic', {})
    if dynamic_config.get('enabled', False):
        expertise_manager = init_expertise_manager(config)
        expertise_manager.start_background_worker()
        logger.info("Dynamic category expertise enabled with background worker")

        # Register cleanup handler for expertise manager
        import atexit
        def cleanup_expertise_manager():
            em = get_expertise_manager()
            if em:
                em.stop_background_worker()
                logger.info("Expertise manager background worker stopped")
        atexit.register(cleanup_expertise_manager)

    # Initialize ICL labeler for AI-assisted labeling if configured
    icl_config = config.get('icl_labeling', {})
    if icl_config.get('enabled', False):
        from potato.ai.icl_labeler import init_icl_labeler, get_icl_labeler
        icl_labeler = init_icl_labeler(config)
        icl_labeler.start_background_worker()
        logger.info("ICL (In-Context Learning) labeler enabled with background worker")

        # Register cleanup handler for ICL labeler
        import atexit
        def cleanup_icl_labeler():
            labeler = get_icl_labeler()
            if labeler:
                labeler.stop_background_worker()
                labeler.save_state()
                logger.info("ICL labeler background worker stopped and state saved")
        atexit.register(cleanup_icl_labeler)

    # Initialize directory watcher if configured
    if "data_directory" in config:
        from potato.directory_watcher import init_directory_watcher, get_directory_watcher
        dw = init_directory_watcher(config)
        if dw:
            # Load all files from the directory
            count = dw.load_directory()
            logger.info(f"Loaded {count} instances from data_directory: {config['data_directory']}")

            # The search index was built above, BEFORE this load, so it
            # indexed nothing. /admin/api/search answered {"count": 0} on a
            # corpus where every item matched -- indistinguishable from "no
            # matches" -- and the curation catalog went with it.
            if count:
                try:
                    from potato.search import reindex_from_item_state
                    reindex_from_item_state(config)
                except Exception as e:
                    logger.warning(f"Search reindex after directory load skipped: {e}")

            # Start watching if enabled
            if config.get("watch_data_directory", False):
                dw.start_watching()
                logger.info(f"Directory watching enabled (poll interval: {config.get('watch_poll_interval', 5.0)}s)")

            # Register cleanup handler
            import atexit
            def cleanup_directory_watcher():
                watcher = get_directory_watcher()
                if watcher:
                    watcher.stop()
                    logger.info("Directory watcher stopped")
            atexit.register(cleanup_directory_watcher)



def run_server(args):
    """
    Run the Flask server with the given arguments.
    """

    # Initialize configuration
    init_config(args)

    # Apply command line flags that override config settings
    if args.require_password is not None:
        # Command line flag takes precedence over config file
        config["require_password"] = args.require_password
        logger.debug(f"Password requirement set from command line: {args.require_password}")

    # Handle require_no_password (inverse of require_password) for backwards compatibility
    # This is commonly used in Prolific/MTurk configs
    if config.get("require_no_password", False):
        config["require_password"] = False
        logger.debug("Password requirement disabled via require_no_password config")

    # For URL-direct login, automatically disable password requirement
    login_config = config.get('login', {})
    if login_config.get('type') in ['url_direct', 'prolific']:
        config["require_password"] = False
        logger.debug(f"Password requirement disabled for {login_config.get('type')} login type")

    # Override port from command line if specified
    if args.port is not None:
        config["port"] = args.port
        logger.debug(f"Port set from command line: {args.port}")

    # Apply persist_sessions flag from command line.
    #
    # Only when it was given. `--persist-sessions` is store_true with no `--no-`
    # counterpart, so its absence can never mean "turn this off" -- and writing
    # the default here overwrote `persist_sessions: true` from the config file
    # on the path everyone uses. The author got no error, no warning and not the
    # behaviour, and `configure_session`'s refusal to run persistent sessions
    # without a `secret_key` never saw the value, so the one configuration the
    # code goes out of its way to reject was the one that booted quietly.
    if getattr(args, "persist_sessions", False):
        config["persist_sessions"] = True
        logger.debug("Session persistence enabled from command line")

    # --- Add support for random seed ---
    # Admins can set 'random_seed' in config YAML to control assignment randomness (default 1234)
    if "random_seed" not in config:
        config["random_seed"] = 1234
    logger.info(f"Assignment random seed set to: {config['random_seed']}")
    # -----------------------------------

    # Set up centralized logging with appropriate verbosity
    setup_logging(
        verbose=config.get("verbose", False),
        debug=config.get("debug", False) or config.get("very_verbose", False),
        debug_log=config.get("debug_log"),
        log_dir=config.get("output_annotation_dir"),
    )

    # Log debug phase setting if specified
    if config.get("debug_phase"):
        logger.info(f"Debug phase set to: {config['debug_phase']}")

    # Ensure that the task directory exists
    task_dir = config["task_dir"]
    if not os.path.exists(task_dir):
        os.makedirs(task_dir)

    # Ensure that the output annotation directory exists
    output_annotation_dir = config["output_annotation_dir"]
    if not os.path.exists(output_annotation_dir):
        os.makedirs(output_annotation_dir)

    _restore_backup_before_state_loads(config)

    # Initialize authenticator
    UserAuthenticator.init_from_config(config)

    init_user_state_manager(config)
    init_item_state_manager(config)

    # Initialize AI prompt and wrapper BEFORE load_all_data() because
    # template generation needs get_ai_wrapper() to return the AI help div
    if config.get("ai_support", {}).get("enabled", False):
        logger.info("Initializing AI prompt and wrapper...")
        init_ai_prompt(config)
        init_dynamic_ai_help()

    # Before the corpus loads: add_item() runs the automation rules per item.
    _init_automation_manager_early(config)

    load_all_data(config)

    # Initialize AI cache manager AFTER load_all_data() because
    # it needs item_state_manager to be fully initialized for warmup
    if config.get("ai_support", {}).get("enabled", False):
        logger.info("Initializing AI cache manager...")
        init_ai_cache_manager()
        # Report the endpoint, not the try block. This said "AI support
        # initialized successfully" two lines under "AI endpoint unavailable at
        # startup", so an author grepping the boot log for the AI subsystem
        # found the success line and stopped reading.
        _ai_manager = get_ai_cache_manager()
        if _ai_manager is not None and getattr(_ai_manager, "ai_endpoint", None) is not None:
            logger.info("AI support initialized successfully")
        else:
            logger.error(
                "AI support is enabled in the config but no endpoint could be "
                "created, so no assistant will appear on any item. See the "
                "endpoint warning above for the reason.")
    
    # Initialize Solo Mode if enabled
    if config.get("solo_mode", {}).get("enabled", False):
        logger.info("Initializing Solo Mode...")
        init_solo_mode_manager(config)
        logger.info("Solo Mode initialized successfully")

    # Initialize QDA Mode if enabled
    if config.get("qda_mode", {}).get("enabled", False):
        logger.info("Initializing QDA Mode...")
        init_qda_mode_manager(config)
        logger.info("QDA Mode initialized successfully")

    # Initialize Boundary Lab if enabled
    if config.get("boundary_probing", {}).get("enabled", False):
        logger.info("Initializing Boundary Lab...")
        from potato.boundary import init_boundary_manager
        init_boundary_manager(config)
        logger.info("Boundary Lab initialized successfully")
    # Initialize Truth Serum if enabled
    if config.get("truth_serum", {}).get("enabled", False):
        logger.info("Initializing Truth Serum...")
        from potato.truth_serum import init_truth_serum_manager
        init_truth_serum_manager(config)
        logger.info("Truth Serum initialized successfully")
    # Initialize Think-Aloud if enabled
    if config.get("thinkaloud", {}).get("enabled", False):
        logger.info("Initializing Think-Aloud...")
        from potato.thinkaloud import init_thinkaloud_manager
        init_thinkaloud_manager(config)
        logger.info("Think-Aloud initialized successfully")
    # Initialize Pocket Mode if enabled
    if config.get("pocket", {}).get("enabled", False):
        logger.info("Initializing Pocket Mode...")
        from potato.pocket.routes import init_pocket
        init_pocket(config)
        logger.info("Pocket Mode initialized successfully")
    # Initialize Psychometrics if enabled
    if config.get("psychometrics", {}).get("enabled", False):
        logger.info("Initializing Psychometrics...")
        from potato.psychometrics import init_psychometrics_manager
        init_psychometrics_manager(config)
        logger.info("Psychometrics initialized successfully")
    # Initialize Multiplayer Rooms if enabled
    _init_rooms_if_enabled(config)
    _init_collab_if_enabled(config)

    # Initialize Judge Calibration if enabled
    if config.get("judge_calibration", {}).get("enabled", False):
        logger.info("Initializing Judge Calibration...")
        from potato.judge_calibration import init_judge_calibration_manager
        init_judge_calibration_manager(config)
        logger.info("Judge Calibration initialized successfully")

    # Initialize the labeling engine if enabled
    _init_labeling_engine_if_enabled(config)

    # Keep ICL prompts restricted to the codebook's current set: a
    # change listener re-syncs live scheme labels on any codebook edit.
    try:
        from potato.codebook.schema_bridge import install_codebook_icl_sync
        install_codebook_icl_sync()
    except Exception as e:
        logger.warning(f"Codebook ICL sync not installed: {e}")

    # Auto-detect cases from item metadata (no-op unless cases enabled
    # or QDA mode is on).
    try:
        from potato.cases import init_cases_from_config
        init_cases_from_config(config)
    except Exception as e:
        logger.warning(f"Cases auto-detect skipped: {e}")

    # Group traces into sessions by session_id/thread_id (no-op unless
    # sessions enabled).
    try:
        from potato.sessions import init_sessions_from_config
        init_sessions_from_config(config)
    except Exception as e:
        logger.warning(f"Sessions auto-detect skipped: {e}")

    # Enroll instances into the review workflow board (no-op unless
    # review_workflow enabled).
    try:
        from potato.review_workflow import init_review_workflow_from_config
        init_review_workflow_from_config(config)
    except Exception as e:
        logger.warning(f"Review workflow init skipped: {e}")

    # Build the universal search index (no-op if search disabled).
    try:
        from potato.search import init_search_from_item_state
        init_search_from_item_state(config)
    except Exception as e:
        logger.warning(f"Search index init skipped: {e}")

    # Initialize quality control manager if any QC features are enabled
    if quality_control_needed(config):
        task_dir = config.get('task_dir', os.path.dirname(config.get('config_file', '')))
        init_quality_control_manager(config, task_dir)
        logger.info("Quality control manager initialized")
        from potato.assist_holdout import announce_qc_floor
        announce_qc_floor(config)

    # Assistance arms may not be reshuffled once anyone has answered.
    from potato.assist_holdout import check_experiment_record
    check_experiment_record(config)

    # Initialize adjudication manager if configured
    if config.get('adjudication', {}).get('enabled', False):
        init_adjudication_manager(config)
        logger.info("Adjudication manager initialized")

    # Initialize RBAC + per-cohort schema resolver (always; cheap and lazy-safe)
    from potato.server_utils.rbac import init_rbac_manager
    from potato.server_utils.cohort_schemes import init_cohort_scheme_resolver
    init_rbac_manager(config)
    init_cohort_scheme_resolver(config)

    # Initialize knowledge base manager for entity linking
    init_kb_manager(config)
    logger.info("Knowledge base manager initialized")

    # Two blocks that ran without ever announcing themselves. The standard way
    # to check a feature took -- enable it, look for its initialization line --
    # had nothing to look for, so "on and working" and "silently ignored"
    # printed the same thing at boot: nothing.
    keystroke_cfg = config.get("keystroke_logging") or {}
    if keystroke_cfg.get("enabled"):
        logger.info(
            "Keystroke logging enabled (raw streams in project.sqlite, "
            "summaries mirrored into behavioral data)")

    budget_cfg = config.get("ai_budget") or {}
    if budget_cfg.get("cap_usd") is not None:
        logger.info("AI budget cap set at $%s for this run",
                    budget_cfg.get("cap_usd"))

    _init_optional_subsystems(config)

    # Initialize webhook emitter if configured
    if config.get('webhooks', {}).get('enabled', False):
        from potato.webhooks import init_webhook_emitter, get_webhook_emitter
        init_webhook_emitter(config)
        logger.info("Webhook emitter initialized")

        import atexit
        def cleanup_webhook_emitter():
            emitter = get_webhook_emitter()
            if emitter:
                emitter.stop()
                logger.info("Webhook emitter stopped")
        atexit.register(cleanup_webhook_emitter)

    # The HuggingFace backup used to be started here. It now runs from
    # configure_app(), because this function is only reached by `potato start`:
    # every container starts through the create_app WSGI factory, so a backup
    # wired here never ran on the hosts whose disks do not survive a restart.

    # Initialize WaveformService for audio annotation if configured
    _init_waveform_service(config)

    # Log password requirement status
    logger.info(f"Password authentication required: {config.get('require_password', True)}")

    # Create and configure the Flask app
    app = create_app()

    # OAuth is registered on the app inside create_app(), so the gunicorn
    # factory path gets it too.

    # Run the Flask app
    host = config.get("host", "0.0.0.0")
    port = config.get("port", 8000)

    # --ssl-cert/--ssl-key used to be parsed and then dropped, so the server
    # served plaintext while the operator thought it was serving TLS.
    ssl_context = None
    if config.get("ssl_cert") and config.get("ssl_key"):
        ssl_context = (config["ssl_cert"], config["ssl_key"])
        logger.info("Serving over HTTPS using cert %s", config["ssl_cert"])

    # Two different things are spelled `debug`. Potato's own conveniences
    # (debug phases, verbose logging) are safe to keep wherever
    # the operator asked for them. Flask's `debug=True` additionally serves the
    # Werkzeug interactive debugger, which is a remote console for anyone who
    # can reach a traceback. Those are separable, and only the second one has
    # to be refused off loopback.
    from potato.server_utils.admin_key import is_loopback_bind

    debug_requested = config.get("debug", False)
    loopback = is_loopback_bind({"host": host})

    # Debug servers start on any bind, the default 0.0.0.0 included, so they
    # can be reached from other machines (2.8.2 to 2.11 refused to start
    # unless --host 127.0.0.1 was given, which broke `potato start ... --debug`).
    # What stays local: the admin-key bypass applies only to requests from
    # this machine (admin_key.debug_grants_admin), and the Werkzeug interactive
    # debugger, a Python console for whoever can reach a traceback, is served
    # only on a loopback bind.
    werkzeug_debug = bool(debug_requested and loopback)

    if debug_requested:
        if loopback:
            logger.warning("debug is on. Bound to %s: reachable from this machine "
                           "only. Admin pages open without a key, except for "
                           "requests a proxy forwarded; Werkzeug debugger on.",
                           host)
        else:
            logger.warning(
                "debug is on. Bound to %s: reachable from other machines, so "
                "debug phases (and the shared debug_user they sign in) apply to "
                "anyone who can connect. Admin pages open without a key only from this "
                "machine (http://localhost:%s); other machines need the admin "
                "API key. The Werkzeug interactive debugger is off on this bind.",
                host, port)

    # Use threaded=True so background LLM calls (solo mode refinement,
    # edge case synthesis, etc.) don't block the HTTP server.
    app.run(host=host, port=port, debug=werkzeug_debug,
            use_reloader=False, threaded=True, ssl_context=ssl_context)


# Define the main entry point for the Flask server
def main():
    """
    Main entry point for the Flask server

    This function initializes the application, loads data, and runs the server.
    """
    # ``--version`` has to answer BEFORE the parser runs. `mode` and
    # `config_file` are both required positionals, so `potato --version` used to
    # exit 2 with a usage block -- which reads as a broken install rather than a
    # missing flag, and made `potato --version || pip install potato-annotation`
    # always take the install branch and drop a wheel on a working checkout.
    # `version` is accepted as a bare word too, because people type both.
    if len(sys.argv) > 1 and sys.argv[1] in ('--version', '-V', 'version'):
        from potato.version_info import version_report
        print(version_report())
        sys.exit(0)

    # ``transcripts`` is dispatched before the server's own argument parsing.
    # It takes input paths rather than a config file and has its own flags, so
    # routing it through the server parser would mean bending both.
    if len(sys.argv) > 1 and sys.argv[1] == 'transcripts':
        from potato.transcript_cli import main as transcripts_main
        sys.exit(transcripts_main(sys.argv[2:]))

    # ``convokit`` is dispatched the same way and for the same reason: it takes a
    # corpus name or path rather than a config file.
    if len(sys.argv) > 1 and sys.argv[1] == 'convokit':
        from potato.convokit.cli import main as convokit_main
        sys.exit(convokit_main(sys.argv[2:]))

    # ``import`` generates a project from an existing annotation file (COCO,
    # ...), so it takes input paths rather than a config file.
    if len(sys.argv) > 1 and sys.argv[1] == 'import':
        from potato.importers.cli import main as import_main
        sys.exit(import_main(sys.argv[2:]))

    # ``download-models`` fetches segmentation weights. Dispatched here for the
    # same reason as the others: it takes a model name, not a config file.
    if len(sys.argv) > 1 and sys.argv[1] == 'download-models':
        from potato.models_cli import main as models_main
        sys.exit(models_main(sys.argv[2:]))

    # ``training`` runs the training agent and manages its backends. The agent
    # runs on a machine with no config file, so it cannot take the server's.
    if len(sys.argv) > 1 and sys.argv[1] == 'training':
        from potato.training.cli import main as training_main
        sys.exit(training_main(sys.argv[2:]))

    # ``vendor`` installs the large browser libraries some features need. It
    # takes bundle names, not a config file.
    if len(sys.argv) > 1 and sys.argv[1] == 'vendor':
        from potato.vendoring.cli import main as vendor_main
        sys.exit(vendor_main(sys.argv[2:]))

    # ``deid`` makes a de-identified copy of DICOM and NIfTI files before
    # they go in a media directory. Paths, not a config file.
    if len(sys.argv) > 1 and sys.argv[1] == 'deid':
        from potato.media.deid import main as deid_main
        sys.exit(deid_main(sys.argv[2:]))

    # ``dicomweb`` lists series on (QIDO-RS) or pushes files to (STOW-RS) a
    # DICOMweb server named in a config.
    if len(sys.argv) > 1 and sys.argv[1] == 'dicomweb':
        from potato.media.dicomweb import main as dicomweb_main
        sys.exit(dicomweb_main(sys.argv[2:]))

    # ``monai-label`` sends images and finished labels to the MONAI Label
    # server in a config's monai_label.loop, starts training, shows status.
    if len(sys.argv) > 1 and sys.argv[1] == 'monai-label':
        from potato.media.monai_loop import main as monai_label_main
        sys.exit(monai_label_main(sys.argv[2:]))

    # ``deploy`` puts a task on a host and takes it down again. It has its own
    # subcommands and flag set, so it does not fit the mode + config_file
    # positional shape the server parser uses.
    # ``export`` writes a study's annotations in another format. Error
    # messages and docs have long told people to run `potato export`, but
    # only `python -m potato.export` existed.
    if len(sys.argv) > 1 and sys.argv[1] == 'export':
        from potato.export.cli import main as export_main
        sys.argv = ["potato export"] + sys.argv[2:]
        export_main()
        sys.exit(0)

    if len(sys.argv) > 1 and sys.argv[1] == 'recordings':
        from potato.recordings import main as recordings_main
        sys.exit(recordings_main(sys.argv[2:]))

    if len(sys.argv) > 1 and sys.argv[1] == 'deploy':
        from potato.deploy.cli import main as deploy_main
        sys.exit(deploy_main(sys.argv[2:]))

    # ``share`` serves a task on a temporary public URL through a tunnel.
    if len(sys.argv) > 1 and sys.argv[1] == 'share':
        from potato.deploy.share_cli import main as share_main
        sys.exit(share_main(sys.argv[2:]))

    # ``validate`` and ``preview`` inspect a config without starting anything.
    # They take a config file like the server modes do, but each carries flags
    # (--strict/--json, --format/--layout-only) that would collide with the
    # server parser's, and registering them there would pull all ~24 server
    # flags into their --help.
    if len(sys.argv) > 1 and sys.argv[1] == 'validate':
        from potato.validate_cli import main as validate_main
        sys.exit(validate_main(sys.argv[2:]))

    if len(sys.argv) > 1 and sys.argv[1] == 'preview':
        from potato.preview_cli import main as preview_main
        sys.exit(preview_main(sys.argv[2:]))

    # ``mcp`` runs the Model Context Protocol server that coding agents connect
    # to. Its own subcommands (serve/tools/config), and `serve` takes a --root
    # rather than a config file.
    if len(sys.argv) > 1 and sys.argv[1] == 'mcp':
        from potato.mcp_server.cli import main as mcp_main
        sys.exit(mcp_main(sys.argv[2:]))

    # ``label`` drives the labeling engine headless: run, status, certify,
    # export, calls. See potato/labeling_engine/cli.py.
    if len(sys.argv) > 1 and sys.argv[1] == 'label':
        from potato.labeling_engine.cli import main as label_main
        sys.exit(label_main(sys.argv[2:]))

    # ``flight`` adds drone flight metadata (DJI SRT, photo EXIF/XMP) to a
    # data file's items. See potato/media/flight.py.
    if len(sys.argv) > 1 and sys.argv[1] == 'flight':
        from potato.media.flight import main as flight_main
        sys.exit(flight_main(sys.argv[2:]))
    # ``gene-loci`` builds a gene-model curation project from a genome and its
    # predictors. See potato/genomics/loci.py.
    if len(sys.argv) > 1 and sys.argv[1] == 'gene-loci':
        from potato.genomics.loci import main as gene_loci_main
        sys.exit(gene_loci_main(sys.argv[2:]))

    # ``serve-model`` serves a finished training run. See potato/serve_model.py.
    if len(sys.argv) > 1 and sys.argv[1] == 'serve-model':
        from potato.serve_model import main as serve_model_main
        sys.exit(serve_model_main(sys.argv[2:]))

    # ``plugins`` lists installed plugins, or loads one to check it.
    if len(sys.argv) > 1 and sys.argv[1] == 'plugins':
        from potato.plugins import main as plugins_main
        sys.exit(plugins_main(sys.argv[2:]))

    # ``snapshot`` freezes a project under a citable id. See potato/snapshots.
    if len(sys.argv) > 1 and sys.argv[1] == 'snapshot':
        from potato.snapshots.cli import main as snapshot_main
        sys.exit(snapshot_main(sys.argv[2:]))

    # Parse command line arguments
    args = arguments()

    if args.mode == 'start':
        logger.info("Starting server mode")
        from potato.server_utils.config_module import (
            ConfigSecurityError, ConfigValidationError)
        try:
            run_server(args)
        except (ConfigSecurityError, ConfigValidationError, FileNotFoundError) as e:
            # init_config has already printed the message. A traceback after
            # it pushed the part that says what to do off the screen.
            if getattr(e, "_potato_reported", False):
                sys.exit(1)
            raise
    elif args.mode == 'reset-password':
        logger.info("Starting password reset")
        from potato.password_reset import cli_reset_password
        cli_reset_password(args)
        return
    elif args.mode == 'migrate':
        logger.info("Starting config migration")
        from potato.migrate_cli import main as migrate_main
        # Pass arguments to migrate CLI
        migrate_args = [args.config_file]
        if args.to_v2:
            migrate_args.append("--to-v2")
        if args.output_file:
            migrate_args.extend(["--output", args.output_file])
        if args.in_place:
            migrate_args.append("--in-place")
        if args.dry_run:
            migrate_args.append("--dry-run")
        if args.quiet:
            migrate_args.append("--quiet")
        sys.exit(migrate_main(migrate_args))
    elif args.mode == 'codebook':
        logger.info("Starting codebook initialization")
        from potato.codebook_cli import main as codebook_main
        # Forward --dry-run: dropping it made `potato codebook --dry-run`
        # write every code it was asked only to report.
        codebook_args = [args.config_file]
        if args.dry_run:
            codebook_args.append("--dry-run")
        sys.exit(codebook_main(codebook_args))
    elif args.mode == 'repair-annotations':
        logger.info("Starting single-select annotation repair")
        from potato.repair_cli import run_repair
        sys.exit(run_repair(args))

    logger.info("Annotation platform shutdown complete")


# Main entry point
if __name__ == "__main__":
    main()

