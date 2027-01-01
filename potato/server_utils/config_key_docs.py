"""
Human- and machine-readable documentation for Potato's config keys.

`KNOWN_CONFIG_KEYS` in `config_module.py` is the authoritative list of key
*names* -- it is what `validate_unknown_keys()` checks typos against -- but it
carries no other information. Its values are `None`, a `set` of sub-key names,
or a nested `dict`, and that shape is load-bearing for the recursive walk, so
there is nowhere in it to put a type, a default, or a sentence of prose.

This module supplies that missing half as a parallel table keyed by **dotted
path**, which is what lets nested keys be documented at all: `_object_schema()`
in `config_schema.py` emitted a bare `{}` for every sub-key, so
`attention_checks.failure_handling` had no type and no description anywhere in
the published JSON Schema.

Consumers:

    config_schema.build_config_schema()      -> description / type / default / examples
    scripts/generate_config_reference.py     -> the Description and Default columns
    potato/mcp_server/                       -> the describe_config_key tool

Coverage is a ratchet rather than a requirement: `tests/unit/test_config_key_docs.py`
tolerates the keys that were already undocumented when this table was introduced
but fails on any *new* key that arrives without an entry, so the gap can only
shrink.

Usage:
    from potato.server_utils.config_key_docs import get_key_doc, iter_key_docs
    doc = get_key_doc("attention_checks.frequency")
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, Optional, Tuple


class _Unset:
    """Sentinel distinguishing 'no default' from a default of None/False/0."""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "<unset>"

    def __bool__(self) -> bool:
        return False


UNSET = _Unset()


@dataclass(frozen=True)
class ConfigKeyDoc:
    """What a config key is for, and what shape it takes.

    Attributes:
        summary: One line, no trailing period needed. Written for someone --
            or something -- deciding whether this is the key they want.
        type: JSON Schema type name, or several joined by "|" for the keys that
            genuinely accept more than one shape -- `num_annotators_per_item` is
            an integer or a per-category mapping, and `phases` is a list or an
            ordered mapping. Must not contradict `_OPTIONAL_INT_FIELDS` or
            `_OPTIONAL_BOOL_FIELDS` in config_module, which remain the authority
            for the keys they cover. Use "any" when nothing useful can be said.
        default: The value the server behaves as if it saw. `UNSET` when the key
            has no meaningful default or the default is computed.
        required: True only for keys `validate_yaml_structure()` insists on.
        category: Grouping for the generated reference. Owning it here keeps
            a new key from silently landing in the "Other" bucket.
        example: A short illustrative value.
        see_also: Related dotted paths.
        minimum, maximum: The inclusive range the server enforces for a
            number, so an editor flags what `validate` would refuse.
    """

    summary: str
    type: str = "any"
    default: Any = UNSET
    required: bool = False
    category: str = "Other"
    example: Any = None
    see_also: Tuple[str, ...] = field(default_factory=tuple)
    minimum: Optional[float] = None
    maximum: Optional[float] = None


_D = ConfigKeyDoc

# Category labels. `scripts/generate_config_reference.py` decides the order they
# are printed in; membership is decided here, next to each key.
CORE = "Core / Required"
DATA = "Data Sources"
ANNOT = "Annotation"
AUTH = "Authentication / Login"
SERVER = "Server"
QC = "Quality Control"
AI = "AI Support"
UI = "UI & Layout"
ASSIGN = "Assignment & Sessions"
FEATURES = "Advanced Features"
CONTENT = "Content"
DEBUG = "Debug / Logging"
INTEG = "External Integrations"
# Labels that already existed as sections in the generated reference (they were
# spelled out in CATEGORY_ORDER in scripts/generate_config_reference.py before
# this table reached their keys). Mirrored here so a documented key keeps the
# section it has always printed in rather than migrating on the first edit.
QDA = "Qualitative Coding (QDA)"
ANNOT_FEAT = "Annotation Features"
MEDIA = "Media"
PUBLISHING = "Publishing & Export"
AGENT = "Agent"
AGENT_EVAL = "Agent Evaluation Suite"
WORKFLOW = "Workflow & Phases"


CONFIG_KEY_DOCS: Dict[str, ConfigKeyDoc] = {
    # ---------------------------------------------------------------- core --
    "annotation_task_name": _D(
        "Display name for the task, shown in the browser title and the header",
        type="string", required=True, category=CORE, example="Sentiment Annotation",
    ),
    "task_dir": _D(
        "Root directory every other relative path in this config resolves "
        "against, and the boundary path validation refuses to escape",
        type="string", required=True, category=CORE, example=".",
        see_also=("output_annotation_dir",),
    ),
    "output_annotation_dir": _D(
        "Directory annotations, user state and exports are written to",
        type="string", required=True, category=CORE, example="annotation_output/",
    ),
    "output_annotation_format": _D(
        "Deprecated, and read as `export_annotation_format` at load time with "
        "a warning (`json` becomes `jsonl`, since no exporter is called "
        "`json`). It will stop being read in a later release, so rename it. "
        "Annotations are stored as "
        "`<output_annotation_dir>/<user>/user_state.json` whatever it says; "
        "this key never changed that",
        type="string", default="", category=CORE, example="jsonl",
        see_also=("export_annotation_format", "output_annotation_dir"),
    ),
    "item_properties": _D(
        "Maps the fields of your data file onto the roles Potato needs: which "
        "field is the identifier and which holds the text to annotate",
        type="object", required=True, category=CORE,
    ),
    "item_properties.id_key": _D(
        "Field holding each item's unique identifier",
        type="string", required=True, category=CORE, example="id",
    ),
    "item_properties.text_key": _D(
        "Field holding the text shown to the annotator",
        type="string", required=True, category=CORE, example="text",
    ),
    "item_properties.category_key": _D(
        "Field holding a category label, used by category-based assignment",
        type="string", category=CORE, see_also=("assignment_strategy",),
    ),
    "item_properties.private_keys": _D(
        "Item fields the annotator's browser never receives: left out of the "
        "page's item data and the instance-data APIs, and kept in exports. Use "
        "it for fields such as the model behind each response in a blind "
        "pairwise comparison",
        type="array", category=CORE, example=["model_a", "model_b"],
        see_also=("item_properties.text_key",),
    ),
    "item_properties.kwargs": _D(
        "Extra per-item fields to carry through to the display layer",
        type="object", category=CORE,
    ),
    "text_as_image": _D(
        "Render each item's text to a PNG so annotators cannot copy or paste it",
        type="boolean|object", default=False, category=QC,
        example=True,
        see_also=("item_properties.text_key",),
    ),
    "text_as_image.enabled": _D(
        "Turn the picture on, when text_as_image is written as a mapping",
        type="boolean", default=True, category=QC,
    ),
    "text_as_image.font_size": _D(
        "Point size of the text in the picture",
        type="integer", default=18, category=QC, example=20,
    ),
    "text_as_image.max_width": _D(
        "Width of the picture in CSS pixels",
        type="integer", default=900, category=QC, example=800,
    ),
    "text_as_image.font_path": _D(
        "A .ttf or .otf font for the picture, relative to task_dir. Without "
        "it, Potato tries DejaVu Sans, Arial, then Liberation Sans, then "
        "Pillow's ASCII-only default",
        type="string", category=QC, example="fonts/DejaVuSans.ttf",
    ),
    "task_description": _D(
        "Short description of the task, shown to annotators",
        type="string", category=CORE,
    ),
    "annotation_task_description": _D(
        "Longer task description; falls back to task_description when absent",
        type="string", category=CORE,
    ),

    # ---------------------------------------------------------------- data --
    "data_files": _D(
        "Input data files. JSON, JSONL, CSV and TSV are all accepted; JSON may "
        "be either an array of objects or one object per line",
        type="array", category=DATA, example=["data/items.json"],
        see_also=("data_directory", "data_sources"),
    ),
    "data_directory": _D(
        "Load every data file in a directory instead of listing them",
        type="string", category=DATA, see_also=("watch_data_directory",),
    ),
    "data_directory_encoding": _D(
        "Text encoding used to read files under data_directory",
        type="string", default="utf-8", category=DATA,
    ),
    "data_sources": _D(
        "Remote or live inputs (url, s3, huggingface, google_sheets, database, "
        "google_drive, dropbox, file), optionally polled for new rows",
        type="array", category=DATA,
    ),
    "watch_data_directory": _D(
        "Rescan data_directory while the server runs and pick up new files",
        type="boolean", default=False, category=DATA,
        see_also=("watch_poll_interval",),
    ),
    "watch_poll_interval": _D(
        "Seconds between rescans when watch_data_directory is on",
        type="number", default=5.0, category=DATA,
    ),
    "partial_loading": _D(
        "Load items lazily rather than reading every file at startup",
        type="object", category=DATA,
    ),
    "data_cache": _D(
        "Cache for remote data sources",
        type="object", category=DATA,
    ),
    "data_cache.enabled": _D("Turn the remote-source cache on", type="boolean", category=DATA),
    "data_cache.ttl_seconds": _D(
        "How long a cached fetch stays fresh", type="integer", category=DATA,
    ),
    "data_cache.max_size_mb": _D(
        "Cache size ceiling in megabytes", type="integer", category=DATA,
    ),
    "dicomweb": _D(
        "DICOMweb servers volume_annotation items can name a series on "
        "(dicomweb://<server>/studies/<UID>/series/<UID>). The series is fetched "
        "with WADO-RS on first use and kept under <task_dir>/.potato/dicomweb, or "
        "dicomweb.cache_dir",
        type="object", category=MEDIA,
    ),
    "dicomweb.servers": _D(
        "Servers by name, each with url (the DICOMweb root) and token_env (an "
        "environment variable holding a bearer token, optional). Items name a "
        "server, never a URL",
        type="object", category=MEDIA,
        example={"pacs": {"url": "https://pacs.example.org/dicom-web",
                          "token_env": "PACS_TOKEN"}},
    ),
    "dicomweb.cache_dir": _D(
        "Where fetched series are kept. Default <task_dir>/.potato/dicomweb: "
        "outside the output directory, which backups copy, since the files keep "
        "their patient headers",
        type="string", category=MEDIA,
    ),
    "monai_label": _D(
        "MONAI Label servers a volume_annotation scheme's prefill_model can "
        "start items from, and the loop that sends them the study's images and "
        "finished labels, starts training, and lets the model pick the next "
        "item. Run them on a trusted network: MONAI Label has no "
        "authentication of its own beyond an optional token",
        type="object", category=MEDIA,
    ),
    "monai_label.servers": _D(
        "Servers by name, each with url (http or https) and token_env (an "
        "environment variable holding a bearer token, optional)",
        type="object", category=MEDIA,
        example={"local": {"url": "http://127.0.0.1:8000"}},
    ),
    "monai_label.loop": _D(
        "Send each volume item's image (a fresh NIfTI header, never the source "
        "file) and its final label to a MONAI Label server, train its model "
        "every train_after labels, and, with strategy, let its active-learning "
        "strategy choose the next item. Network work runs in a background "
        "thread; GET /admin/api/monai_label shows what was sent and what "
        "failed. CLI: potato monai-label push-images|push-labels|train|status",
        type="object", category=MEDIA,
        example={"server": "local", "model": "segmentation_spleen",
                 "train_after": 10, "strategy": "random"},
    ),
    "monai_label.loop.server": _D(
        "The server, named under monai_label.servers",
        type="string", category=MEDIA, required=True,
    ),
    "monai_label.loop.model": _D(
        "The MONAI Label model whose label values the labels use and which "
        "training runs",
        type="string", category=MEDIA, required=True,
    ),
    "monai_label.loop.schema": _D(
        "The volume_annotation scheme whose answers are sent. Needed only when "
        "the config has more than one",
        type="string", category=MEDIA,
    ),
    "monai_label.loop.trigger": _D(
        "When a label is final: fully_annotated (min_annotators people have "
        "answered; one answer is sent as is, several as their majority) or "
        "adjudicated (an adjudicator decided it). An adjudicated decision is "
        "always preferred, and an item waiting for adjudication is held",
        type="string", default="fully_annotated", category=MEDIA,
    ),
    "monai_label.loop.min_annotators": _D(
        "Answers an item needs before its label is sent. Default: "
        "num_annotators_per_item, or 1 when that is unlimited",
        type="integer", category=MEDIA, minimum=1,
    ),
    "monai_label.loop.consensus": _D(
        "How several answers become one label: majority (per voxel) or staple "
        "(needs three answers; fewer fall back to majority)",
        type="string", default="majority", category=MEDIA,
    ),
    "monai_label.loop.train_after": _D(
        "Start training after this many labels are sent (new or changed). "
        "0 leaves training to potato monai-label train and the admin endpoint",
        type="integer", default=0, category=MEDIA, minimum=0,
    ),
    "monai_label.loop.train_params": _D(
        "Request body for POST /train/<model> (max_epochs, ...)",
        type="object", category=MEDIA,
    ),
    "monai_label.loop.strategy": _D(
        "A MONAI Label active-learning strategy (random, first, epistemic, ...) "
        "that picks each annotator's next item. Needs assignment_strategy: "
        "active_learning; on any error the normal order is used",
        type="string", category=MEDIA,
    ),
    "monai_label.loop.strategy_params": _D(
        "Request body for POST /activelearning/<strategy>",
        type="object", category=MEDIA,
    ),
    "monai_label.loop.strategy_timeout": _D(
        "Seconds to wait for the strategy's answer before using the normal order",
        type="number", default=2.0, category=MEDIA, maximum=30,
    ),
    "monai_label.loop.timeout": _D(
        "Seconds to wait for an image or label upload",
        type="number", default=120.0, category=MEDIA, maximum=3600,
    ),
    "monai_label.loop.push_images_on_start": _D(
        "Queue every item's image for upload when the server starts. Off by "
        "default; potato monai-label push-images does it by hand, and an "
        "item's image is always sent before its first label",
        type="boolean", default=False, category=MEDIA,
    ),
    "serve_raw_medical_files": _D(
        "Let /media/ hand out raw medical files as-is: DICOM, NIfTI, MGZ, "
        "NRRD, MetaImage, Analyze, MINC and clinical recordings (EDF, BDF, "
        "WFDB, BrainVision, EEGLAB, HL7 aECG). Off by default: their headers "
        "carry patient information that volume_annotation's display_tags "
        "filter withholds. When on, they are served like other /media/ "
        "files, under the media_access rule",
        type="boolean", default=False, category=MEDIA,
        see_also=("media_directory", "media_access"),
    ),
    "media_directory": _D(
        "Directory served at /media/ to signed-in users, so data files can "
        "reference local images, audio and video by relative path instead of "
        "an external URL",
        type="string", default="media", category=DATA,
    ),

    # ---------------------------------------------------------- annotation --
    "annotation_schemes": _D(
        "The questions annotators answer. Each entry needs an annotation_type "
        "from the schema registry plus a name and description",
        type="array", category=ANNOT,
    ),
    "phases": _D(
        "Per-phase configuration. Either a list of phase objects or a mapping "
        "with an `order` key. Page types: consent, prestudy, instructions, "
        "training, annotation and poststudy, plus the runtime pages jspsych, "
        "headphone_check and external (oTree, Empirica, hosted surveys). "
        "`counterbalance` (a list of {pages, method: random | latin_square}) "
        "orders groups of pages per participant. Phase-level "
        "annotation_schemes replace the top-level list rather than adding to "
        "it",
        type="array|object", category=ANNOT,
    ),
    "surveyflow": _D(
        "Potato 1.x survey pages. Not read in 2.x, and named at boot if set; "
        "survey pages go under `phases`",
        type="object", category=ANNOT,
    ),
    "training": _D(
        "Qualification phase annotators must pass before real items",
        type="object", category=ANNOT,
    ),
    "pre_annotation": _D(
        "Seed annotations to show as a starting point for each item",
        type="object", category=ANNOT,
    ),
    "pre_annotation.allow_modification": _D(
        "Let annotators change a pre-filled answer. When false, pre-filled "
        "radio, multiselect, text, likert, slider and number answers are "
        "read-only and the server refuses a save that changes them",
        type="boolean", default=True, category=ANNOT,
    ),
    "pre_annotation.show_confidence": _D(
        "Show the model's confidence next to each pre-filled answer",
        type="boolean", default=False, category=ANNOT,
    ),
    "pre_annotation.highlight_low_confidence": _D(
        "Mark pre-filled answers whose confidence is below this number (0 to "
        "1). Unset: nothing is marked",
        type="number", category=ANNOT, minimum=0, maximum=1, example=0.7,
    ),

    "model_review": _D(
        "How the model_review assignment strategy samples items to measure "
        "the model: a random audit of the prelabelled and the empty items, "
        "mixed into the least-confident-first queue",
        type="object", category=ANNOT,
    ),
    "model_review.audit_rate": _D(
        "Share of the prelabelled items in the random audit sample (0 to 1). "
        "People's answers on these estimate the model's accuracy on the whole "
        "project, which worst-first review cannot",
        type="number", default=0.1, category=ANNOT, minimum=0, maximum=1,
    ),
    "model_review.empty_rate": _D(
        "Share of the items the model predicted nothing on in the audit sample "
        "(0 to 1): what makes missed items countable",
        type="number", default=0.1, category=ANNOT, minimum=0, maximum=1,
    ),
    "model_review.audit_share": _D(
        "Share of the items served to reviewers that come from the audit "
        "sample while any are left (0 to 1); the rest are least confident first",
        type="number", default=0.25, category=ANNOT, minimum=0, maximum=1,
    ),
    "model_review.seed": _D(
        "Seed for the audit sample. Changing it draws a different sample",
        type="integer", default=0, category=ANNOT,
    ),

    # ---------------------------------------------------------------- auth --
    "user_config": _D(
        "Who may log in", type="object", category=AUTH,
    ),
    "user_config.allow_all_users": _D(
        "Let anyone register and annotate, rather than only listed users",
        type="boolean", default=True, category=AUTH,
    ),
    "user_config.users": _D(
        "Allowlist of usernames, used when allow_all_users is false",
        type="array", category=AUTH,
    ),
    "authentication": _D(
        "Identity provider settings for SSO and database-backed accounts",
        type="object", category=AUTH,
    ),
    "authentication.method": _D(
        "Which backend holds accounts: in_memory (the default), database, "
        "oauth, saml or clerk",
        type="string", default="in_memory", category=AUTH, example="database",
        see_also=("authentication.user_config_path", "authentication.database_url"),
    ),
    "authentication.user_config_path": _D(
        "JSONL file of registered accounts, one {username, password} object per "
        "line, with the password stored as salt$hash. Under the default "
        "in_memory backend this is the ONLY thing that makes accounts survive a "
        "restart: unset, registrations live in memory and every annotator loses "
        "their login when the server stops, while their annotations remain in "
        "output_annotation_dir. Set it on anything an annotator will come back to",
        type="string", category=AUTH, example="user_config.json",
        see_also=("authentication.method", "user_config.allow_all_users"),
    ),
    "authentication.database_url": _D(
        "SQLAlchemy URL for the database backend; falls back to the "
        "POTATO_DB_CONNECTION environment variable",
        type="string", category=AUTH, example="sqlite:///potato_users.db",
        see_also=("authentication.method",),
    ),
    "authentication.allow_local_login": _D(
        "Keep username/password registration available alongside SSO",
        type="boolean", category=AUTH,
    ),
    "authentication.auto_register": _D(
        "Create an account the first time an SSO identity signs in",
        type="boolean", category=AUTH,
    ),
    "authentication.saml": _D(
        "SAML 2.0 sign-in through an institution's identity provider (method: "
        "saml). Keys: display_name; one of idp_metadata_url (https), "
        "idp_metadata_file or idp {entity_id, sso_url, x509cert, slo_url}; "
        "sp_base_url, sp_entity_id, sp_cert_file + sp_key_file, name_id_format; "
        "user_identity_attribute (default: the NameID, refused when "
        "transient); required_attribute {name, values}; claim_attributes; "
        "want_assertions_encrypted; single_logout (default true: signing out "
        "also ends the IdP session when the IdP has a logout service)",
        type="object", category=AUTH, see_also=("authentication.method",),
    ),
    "authentication.providers": _D(
        "OAuth provider settings, keyed by provider name",
        type="object", category=AUTH,
    ),
    "authentication.allowed_domains": _D(
        "Email domains permitted to sign in through SSO",
        type="array", category=AUTH, example=["umich.edu"],
    ),
    "authentication.allowed_domain": _D(
        "Single-domain form of allowed_domains",
        type="string", category=AUTH,
        see_also=("authentication.allowed_domains",),
    ),
    "authentication.allowed_org": _D(
        "Organization permitted to sign in through SSO",
        type="string", category=AUTH,
    ),
    "authentication.user_identity_field": _D(
        "Which claim from the identity provider becomes the Potato username",
        type="string", category=AUTH, example="email",
    ),
    "login": _D(
        "Login mode. type: password, url_direct, or none",
        type="object", category=AUTH,
    ),
    "login.type": _D(
        "How annotators identify themselves",
        type="string", category=AUTH, example="password",
    ),
    "login.url_argument": _D(
        "Query parameter carrying the user id under url_direct login",
        type="string", category=AUTH, example="PROLIFIC_PID",
    ),
    "login.allow_registration": _D(
        "Accept username/password registration on a study that signs workers "
        "in from their study link (url_direct login or a crowdsourcing "
        "provider). Off by default there, because registering a worker's id "
        "first locks that worker out of the study; set it for a simulator or "
        "a researcher account",
        type="boolean", category=AUTH, default=False,
    ),
    "require_password": _D(
        "Require a password at login", type="boolean", category=AUTH,
    ),
    "require_no_password": _D(
        "Accept a username with no password", type="boolean", category=AUTH,
    ),
    "secret_key": _D(
        "Flask session signing key. Set this for any deployment that must keep "
        "sessions valid across restarts",
        type="string", category=AUTH,
    ),
    "admin_api_key": _D(
        "Shared key for the admin API, sent as the X-API-Key header. Generated "
        "and persisted to {task_dir}/admin_api_key.txt when unset",
        type="string", category=AUTH,
    ),
    "rbac": _D(
        "Role assignments and SSO role mapping", type="object", category=AUTH,
    ),
    "user_roles": _D(
        "Per-user quota and role overrides", type="object", category=AUTH,
    ),

    # -------------------------------------------------------------- server --
    "port": _D(
        "Port to listen on. The -p flag overrides this",
        type="integer", default=8000, category=SERVER,
    ),
    "host": _D(
        "Interface to bind. 0.0.0.0 exposes the server beyond localhost",
        type="string", default="localhost", category=SERVER,
    ),
    "session_timeout_minutes": _D(
        "How long a signed-in session may sit idle before the server clears "
        "it. The clock restarts on every request, so it bounds inactivity, not "
        "the length of a shift",
        type="integer", default=480, category=SERVER,
    ),
    "server": _D(
        "Nested port/host/debug block, an alternative to the top-level keys",
        type="object", category=SERVER,
    ),
    "site_dir": _D(
        "Directory holding the HTML templates for this task",
        type="string", category=SERVER,
    ),
    "site_file": _D(
        "Specific template file to render the annotation page with",
        type="string", category=SERVER,
    ),
    "base_html_template": _D(
        "Ignored. Every page renders through the built-in "
        "base_template_v2.html, so nothing reads this key -- `potato "
        "validate` reports it",
        type="string", category=SERVER,
    ),
    "persist_sessions": _D(
        "Keep annotator sessions across a server restart",
        type="boolean", default=False, category=SERVER,
    ),
    "session_lifetime_days": _D(
        "Days before a persisted session expires",
        type="integer", default=2, category=SERVER,
    ),
    "session_cookie_samesite": _D(
        "SameSite attribute of the session cookie: Lax, Strict or None. Unset "
        "means Lax, except on crowd deployments, where the browser default is "
        "kept so a task embedded in the platform's frame keeps its session. "
        "None requires session_cookie_secure",
        type="string", example="Lax", category=SERVER,
    ),
    "session_cookie_secure": _D(
        "Send the session cookie over HTTPS only. Unset, the cookie is marked "
        "Secure on any request that arrived over HTTPS (directly or through a "
        "trusted proxy) and not otherwise; true marks it always, false never",
        type="boolean", category=SERVER,
    ),
    "api_tokens": _D(
        "Personal API tokens: a script sends `Authorization: Bearer <token>` "
        "and acts as the token's owner, with the owner's role, for that request "
        "only. Users create and revoke their own at /account/tokens",
        type="object", category=SERVER, see_also=("admin_api_key",),
    ),
    "api_tokens.enabled": _D(
        "Accept personal API tokens and serve /account/tokens and /api/tokens",
        type="boolean", default=False, category=SERVER,
    ),
    "api_tokens.max_days": _D(
        "Longest lifetime a new token may be given, in days. A token's default "
        "is 90 days, or this when it is shorter",
        type="integer", default=365, category=SERVER,
    ),
    "security_headers": _D(
        "HTTP security headers set by Potato itself, for a server reached "
        "directly or behind a proxy that does not set them. Annotation pages "
        "stay frameable for crowd platforms",
        type="object", category=SERVER, see_also=("session_cookie_secure",),
    ),
    "security_headers.enabled": _D(
        "Add X-Content-Type-Options: nosniff and Referrer-Policy to every "
        "response, and Strict-Transport-Security to responses served over HTTPS",
        type="boolean", default=False, category=SERVER,
    ),
    "security_headers.hsts_max_age": _D(
        "Strict-Transport-Security max-age in seconds; 0 sends no HSTS header",
        type="integer", default=31536000, category=SERVER,
    ),
    "security_headers.hsts_include_subdomains": _D(
        "Add includeSubDomains to the HSTS header. Only when every subdomain "
        "of the host serves HTTPS",
        type="boolean", default=False, category=SERVER,
    ),
    "security_headers.referrer_policy": _D(
        "Value of the Referrer-Policy header",
        type="string", default="strict-origin-when-cross-origin", category=SERVER,
    ),
    "security_headers.https_redirect": _D(
        "Redirect plain-HTTP requests to HTTPS (308, keeping the method). "
        "/health and /admin/health stay on HTTP for load-balancer probes. "
        "Behind a proxy that terminates TLS, set POTATO_PROXY_FIX=1 so Potato "
        "reads X-Forwarded-Proto; without it every request looks like HTTP and "
        "is redirected forever",
        type="boolean", default=False, category=SERVER,
    ),
    "security_headers.redirect_host": _D(
        "Host the HTTPS redirect sends browsers to (e.g. potato.example.org). "
        "Unset, Flask's SERVER_NAME, else the request's own Host header, which "
        "the client chooses",
        type="string", category=SERVER,
    ),
    "admin_audit_log": _D(
        "Append every admin write and export (who, how they signed in, the "
        "route, the outcome, the item or user acted on) to a JSON-lines file. "
        "true writes admin_audit.jsonl in output_annotation_dir; a string is "
        "the file path (a relative one must stay inside task_dir); false turns "
        "it off. Read it at /admin/api/audit_log",
        type="any", default=True, category=SERVER,
    ),
    "customjs": _D(
        "Ignored. It added a script tag for the old node/ package, which no "
        "page includes since every page moved to base_template_v2.html -- `potato "
        "validate` reports it",
        type="boolean", category=SERVER,
    ),
    "customjs_hostname": _D(
        "Ignored, like `customjs` -- `potato validate` reports it",
        type="string", category=SERVER,
    ),

    # ----------------------------------------------------------- assignment --
    "assignment_strategy": _D(
        "How items are handed out: random, fixed_order, active_learning, "
        "max_diversity, least_annotated, category_based, diversity_clustering, "
        "batch, priority, model_review, psychometric or engine (the labeling "
        "engine's human requests) or llm_confidence (least-confident prelabel "
        "first, items with no prelabel last)",
        type="string", default="fixed_order", category=ASSIGN,
    ),
    "automatic_assignment": _D(
        "Potato 1.x assignment block. Not read, and named at boot if set; use "
        "`assignment_strategy`, `num_annotators_per_item` and "
        "`max_annotations_per_user`",
        type="object", category=ASSIGN,
    ),
    "max_annotations_per_user": _D(
        "Cap on how many dataset items one annotator may receive. Left unset, "
        "the cap is the number of items loaded, so every annotator is offered "
        "the whole corpus, except where items arrive after boot (trace "
        "ingestion, a watched data directory, live database ingestion, or a "
        "redteam_verdict scheme for red-team review): there it is unlimited, so "
        "the later items can be assigned. -1 is explicit unlimited. "
        "Injected attention checks and gold items do not count against it",
        type="integer", default=-1, category=ASSIGN,
    ),
    "max_annotations_per_item": _D(
        "Cap on how many annotators may label one item. -1 means unlimited",
        type="integer", default=-1, category=ASSIGN,
    ),
    "num_annotators_per_item": _D(
        "Target annotators per item. Either a plain count or a mapping carrying "
        "`default` plus overlap-sampling and adaptive-boost rules. Unset (with "
        "no max_annotations_per_item) or 0 means unlimited; a negative count "
        "is refused",
        type="integer|object", category=ASSIGN, example=3,
    ),
    "min_annotators_per_instance": _D(
        "DEPRECATED spelling of num_annotators_per_item, and read as it. "
        "It named a coverage floor that was parsed and never consulted, so "
        "a study asking for three annotators an item collected an unlimited "
        "number. Setting it alongside num_annotators_per_item or "
        "max_annotations_per_item with a different value is refused",
        type="integer", category=ASSIGN,
    ),
    "alert_time_each_instance": _D(
        "Potato 1.x per-item time alert. Not read, and named at boot if set: "
        "no Potato 2 page warns an annotator about time spent on an item",
        type="integer", category=ASSIGN,
    ),
    "max_session_seconds": _D(
        "Not read at the top level, and named at boot if set. The time limit "
        "for a conversation with an agent is "
        "`agent_proxy.sandbox.max_session_seconds`",
        type="integer", category=ASSIGN,
    ),
    "batch_assignment": _D(
        "Split items into named groups and assign whole batches",
        type="object", category=ASSIGN,
    ),
    "batch_assignment.group_by_condition": _D(
        "A `conditions` factor whose levels name the auto-assigned groups. Each "
        "participant gets the group of their assigned level, so each condition "
        "can carry its own items",
        type="string", category=ASSIGN, see_also=("conditions",),
    ),
    "batch_assignment.randomize_within_list": _D(
        "Give each participant their group's items in their own order, seeded "
        "per participant, instead of file order",
        type="boolean", default=False, category=ASSIGN,
        see_also=("batch_assignment.group_by_condition",),
    ),
    "random_seed": _D(
        "Seed for assignment shuffling, so an ordering can be reproduced",
        type="integer", category=ASSIGN,
    ),

    # ------------------------------------------------------ quality control --
    "attention_checks": _D(
        "Insert items with a known answer to detect inattentive annotators",
        type="object", category=QC,
    ),
    "attention_checks.enabled": _D("Turn attention checks on", type="boolean", category=QC),
    "attention_checks.items_file": _D(
        "File holding the attention-check items", type="string", category=QC,
    ),
    "attention_checks.frequency": _D(
        "Insert a check every N items", type="integer", category=QC,
    ),
    "attention_checks.probability": _D(
        "Chance of inserting a check, as an alternative to frequency",
        type="number", category=QC,
    ),
    "attention_checks.min_response_time": _D(
        "Responses faster than this many seconds count as a failure",
        type="number", category=QC,
    ),
    "attention_checks.failure_handling": _D(
        # Declared `string|object` and the validator refuses a string outright.
        # There is nothing a bare action name could mean that omitting the
        # block does not already do, so the registry is what changes.
        "Warn and block thresholds, and the messages shown at each",
        type="object", category=QC,
    ),
    "attention_checks.geometry_iou_tolerance": _D(
        "Overlap a drawn answer must reach to count as correct, as a fraction",
        type="number", category=QC,
    ),
    "gold_standards": _D(
        "Items with known labels, used to score annotators",
        type="object", category=QC,
    ),
    "gold_standards.enabled": _D("Turn gold standards on", type="boolean", category=QC),
    "gold_standards.items_file": _D("File holding the gold items", type="string", category=QC),
    "gold_standards.mode": _D("How gold items are surfaced", type="string", category=QC),
    "gold_standards.frequency": _D("Insert a gold item every N items", type="integer", category=QC),
    # Both said a bare value was accepted, and the validator refuses anything
    # but a mapping. auto_promote also said it promoted ANNOTATORS; it
    # promotes items to gold once enough annotators agree on them.
    "gold_standards.accuracy": _D(
        "Gold accuracy an annotator should hold. A mapping with `min_threshold`, "
        "`evaluation_count`, `on_below_threshold` and `block_message`",
        type="object", category=QC,
    ),
    "gold_standards.accuracy.min_threshold": _D(
        "Accuracy under which an annotator is flagged, as a fraction",
        type="number", category=QC,
    ),
    "gold_standards.accuracy.evaluation_count": _D(
        "Gold items an annotator must answer before the threshold applies",
        type="integer", category=QC,
    ),
    "gold_standards.accuracy.on_below_threshold": _D(
        "`flag` lists annotators under the threshold for the admin; `block` "
        "also stops them and gives them the failure completion code",
        type="string", category=QC,
    ),
    "gold_standards.accuracy.block_message": _D(
        "Message shown to an annotator blocked by `on_below_threshold: block`",
        type="string", category=QC,
    ),
    "gold_standards.auto_promote": _D(
        "Make an item gold once enough annotators agree on it. A mapping with "
        "`enabled`, `min_annotators` and `agreement_threshold`",
        type="object", category=QC,
    ),
    "ai_support.image_key": _D(
        "Item field holding the image, when the item also carries text. Without "
        "it a vision endpoint only ever sees `item_properties.text_key`",
        type="string", category=AI,
    ),
    "item_properties.image_key": _D(
        "Item field holding the image, the counterpart of `text_key`. "
        "`ai_support.image_key` overrides it",
        type="string", category=CORE,
    ),
    "gold_standards.feedback": _D(
        "What an annotator is told after a gold item. A mapping with "
        "`show_correct_answer` and `show_explanation`; both off means silent "
        "scoring",
        type="object", category=QC,
    ),
    "gold_standards.geometry_iou_tolerance": _D(
        "Overlap a drawn answer must reach to count as correct, as a fraction",
        type="number", category=QC,
    ),
    "gold_standards_file": _D(
        "Gold items file, the flat alternative to the gold_standards block",
        type="string", category=QC,
    ),
    "quality_control": _D(
        "Aggregate quality thresholds and actions", type="object", category=QC,
    ),
    "agreement_metrics": _D(
        "Which inter-annotator agreement measures the admin pages compute",
        type="object", category=QC,
    ),
    "agreement_metrics.refresh_interval": _D(
        "Seconds between automatic reloads of the Agreement panel on the "
        "admin dashboard (10 or more). Unset: it loads once with the page",
        type="integer", category=QC, minimum=10, example=60,
    ),
    "agreement_metrics.enabled": _D(
        "Set to false to turn off the Agreement panel's automatic reload",
        type="boolean", default=True, category=QC,
    ),
    "adjudication": _D(
        "Resolve disagreements through an adjudication queue",
        type="object", category=QC,
    ),
    "adjudication.include_machine_annotators": _D(
        "Let declared tools and models into the queue as participants, so a "
        "person resolves what they disagreed about. Off by default, which "
        "leaves an existing queue unchanged",
        type="boolean", default=False, category=QC,
        see_also=("machine_annotators",),
    ),
    "adjudication.min_human_annotations": _D(
        "How many people an item needs before it can be adjudicated, counted "
        "separately from the participant total. Zero is deliberate: several "
        "tools and no human annotator is a valid queue, because the "
        "adjudicator is the person in that design",
        type="integer", default=0, category=QC,
        see_also=("machine_annotators", "adjudication"),
    ),
    "adjudication.require_fully_annotated": _D(
        "Queue an item for adjudication only once it has as many annotators "
        "as the per-item cap asks for. Off by default: an item enters the "
        "queue as soon as min_annotations is met",
        type="boolean", default=False, category=QC,
        see_also=("adjudication.min_annotations", "max_annotations_per_item"),
    ),
    "adjudication.consensus": _D(
        "When agreement resolves an item without the adjudicator. "
        "`unanimous` (default) needs every annotator to agree; `majority` "
        "accepts a label more than half of them gave on each one-answer "
        "scheme (radio, select, likert), so with three coders a 2-1 split is "
        "settled and only a three-way split is queued. Settled items export "
        "with source majority, majority_machine or majority_mixed",
        type="string", default="unanimous", category=QC,
        example="majority",
        see_also=("adjudication.agreement_threshold",),
    ),
    "adjudication.audit_unanimous_rate": _D(
        "Share of settled items (0 to 1) sent to the adjudicator anyway, marked "
        "as an audit, to measure how often agreement is wrong. Despite the "
        "name, it samples every settled item: unanimous ones, ones a majority "
        "settled under consensus: majority, and ones at or above "
        "agreement_threshold. The sample is "
        "drawn from the item id and audit_seed, so it stays the same across "
        "restarts. Decisions on audit items are recorded with audit: true",
        type="number", default=0, category=QC, minimum=0, maximum=1,
        example=0.1, see_also=("adjudication.consensus",),
    ),
    "adjudication.audit_seed": _D(
        "Seed for the audit sample; change it to draw a different sample",
        type="integer", default=0, category=QC,
        see_also=("adjudication.audit_unanimous_rate",),
    ),
    "human_annotations_file": _D(
        "A file, or a list of files, of codes people made outside Potato, "
        "loaded at every boot as those people's answers so agreement and "
        "adjudication can compare them with machine raters. Spreadsheets "
        "(csv, tsv, xlsx) with an id column and a column per coder, or the "
        "row shapes a machine annotator's predictions_file takes. Rows for a "
        "declared machine annotator are refused; the file adds and replaces "
        "answers but never clears them",
        type="string", category=QC,
        see_also=("machine_annotators",),
        example="data/human_codes.csv",
    ),
    "require_fully_annotated": _D(
        "Refuse to advance until every scheme on the page that takes an answer "
        "has one. pure_display and video schemes store nothing and are skipped",
        type="boolean", category=QC,
    ),

    # ------------------------------------------------------------------ ai --
    "ai_support": _D(
        "Model-backed label suggestions shown alongside each item",
        type="object", category=AI,
    ),
    "ai_support.enabled": _D(
        "Turn AI assistance on. Without an endpoint that starts, the boot log "
        "says so and no assistant appears",
        type="boolean", default=False, category=AI,
    ),
    "ai_support.holdout": _D(
        "A randomized no-assistance comparison group: a share of (annotator, "
        "item) pairs see no AI assistance at all, so /admin can report whether "
        "the assistance changed the answers",
        type="object", category=AI,
    ),
    "ai_support.holdout.fraction": _D(
        "Share of (annotator, item) pairs that get no AI assistance, from 0 to 1. "
        "Unset in a study with attention checks or gold standards, it is 0.1, so "
        "that the checks (never assisted) do not stand out; set 0 to switch it off",
        type="number", default=0, category=AI, minimum=0, maximum=1,
    ),
    "ai_support.holdout.salt": _D(
        "Changes which pairs are held out. Keep it fixed for the life of a study",
        type="string", default="", category=AI,
    ),
    "ai_support.endpoint_type": _D(
        "Which backend to talk to, required when ai_support is enabled: "
        "openai, openai_vision, anthropic, anthropic_vision, gemini, "
        "huggingface, ollama, ollama_vision, openrouter (or open_router), "
        "vllm, yolo. The decision models laya and systemone are refused here "
        "(they cannot write text; use them in solo_mode.labeling_models or as "
        "a labeling_engine decision source), and so are sam and sam3",
        type="string", category=AI, example="vllm",
    ),
    "ai_support.ai_config": _D(
        "Everything about the model itself: model, base_url, api_key, "
        "max_tokens, temperature, timeout, include. One level deeper than the "
        "obvious guess — ai_support.model is not read",
        type="object", category=AI,
    ),
    "ai_support.ai_config.model": _D(
        "Model name as the backend spells it",
        type="string", category=AI, example="gpt-4o",
    ),
    "ai_support.ai_config.base_url": _D(
        "An OpenAI-compatible server to use instead of the vendor's: vLLM, "
        "SGLang, LM Studio, llama.cpp, LiteLLM. Setting it also makes api_key "
        "optional, because self-hosted servers do not have one",
        type="string", category=AI, example="http://localhost:8000/v1",
    ),
    "ai_support.ai_config.api_key": _D(
        "Key for a commercial endpoint. Not needed when base_url points at a "
        "self-hosted server; openai and openai_vision also read OPENAI_API_KEY "
        "from the environment",
        type="string", category=AI,
    ),
    "ai_support.ai_config.max_tokens": _D(
        "Cap on the reply. The multi-label formats (a rationale or a keyword "
        "set for every label) need several hundred; below that the reply is "
        "cut off and the assistant renders empty",
        type="integer", default=800, category=AI, example=800,
    ),
    "ai_support.ai_config.temperature": _D(
        "Sampling temperature, 0 to 2", type="number", default=0.1, category=AI,
    ),
    "ai_support.ai_config.timeout": _D(
        "Seconds to wait for the model. Left out, each endpoint applies its "
        "own: 30 for openai, anthropic, gemini, huggingface, vllm and "
        "openrouter, 60 for ollama and the openai/anthropic vision endpoints, "
        "120 for ollama_vision. There is no single default to quote here",
        type="integer", category=AI, example=120,
    ),
    "ai_support.ai_config.include": _D(
        "Which schemes get assistants. Off by default: without it every "
        "assistant button is absent and the page renders an empty ai-help div",
        type="object", category=AI,
    ),
    "ai_support.ai_config.include.all": _D(
        "Show assistants on every scheme. This is the switch most authors "
        "want, and nothing warns when it is missing",
        type="boolean", default=False, category=AI, example=True,
    ),
    "ai_support.ai_config.include.special_include": _D(
        "Per-page, per-scheme assistant list, keyed page number -> annotation "
        "id -> list of assistant names. Use instead of include.all to show "
        "assistants on some schemes only",
        type="object", category=AI,
    ),
    "ai_support.ai_config_file": _D(
        "Path to a separate YAML file holding the endpoint settings, so keys "
        "stay out of the repo. Its keys are merged FLAT into ai_config, so the "
        "file holds model/base_url/api_key directly — a nested ai_config: "
        "block inside it becomes ai_config.ai_config and is ignored. "
        "endpoint_type is the one key lifted to the ai_support level. A "
        "missing file disables AI support with a warning, which "
        "`validate --strict` treats as an error",
        type="string", category=AI, example="ai-config.yaml",
    ),
    "ai_support.ai_config.api_base": _D(
        "Older spelling of base_url, accepted by the openai_vision endpoint",
        type="string", category=AI, see_also=("ai_support.ai_config.base_url",),
    ),
    "ai_support.ai_config.enabled": _D(
        "Read by the visual endpoints as a per-endpoint off switch, leaving the "
        "rest of ai_support in place",
        type="boolean", default=True, category=AI,
    ),
    "ai_support.ai_config.detail": _D(
        "How much of the image the model is charged for: low, high or auto "
        "(openai_vision)",
        type="string", default="auto", category=AI,
    ),
    "ai_support.ai_config.json_mode": _D(
        "Ask the server to constrain output to JSON. Servers without "
        "constrained decoding reject it; the endpoint notices and retries "
        "without, so this rarely needs setting (openai_vision)",
        type="boolean", default=True, category=AI,
    ),
    "ai_support.ai_config.max_image_size": _D(
        "Longest edge, in pixels, an image is downscaled to before it is sent",
        type="integer", category=AI,
    ),
    "ai_support.ai_config.think": _D(
        "Let a reasoning model emit its thinking block. Off keeps the reply to "
        "the answer (vllm)",
        type="boolean", default=False, category=AI,
    ),
    "ai_support.ai_config.classes": _D(
        "Detection classes to keep, by name. Anything else the detector finds "
        "is dropped (yolo)",
        type="array", category=AI,
    ),
    "ai_support.ai_config.custom_classes": _D(
        "Open-vocabulary class names for a detector that accepts them, instead "
        "of its trained label set",
        type="array", category=AI,
    ),
    "ai_support.ai_config.confidence_threshold": _D(
        "Lowest detection score kept", type="number", category=AI,
    ),
    "ai_support.ai_config.iou_threshold": _D(
        "Overlap above which two detections are treated as the same object",
        type="number", category=AI,
    ),
    "ai_support.ai_config.device": _D(
        "Where a local model runs: cpu, cuda, mps",
        type="string", category=AI,
    ),
    "ai_support.ai_config.max_frames": _D(
        "Most frames sampled from a video for one request",
        type="integer", category=AI,
    ),
    "ai_support.ai_config.default_video_fps": _D(
        "Frame rate assumed when a video does not declare one",
        type="number", category=AI,
    ),
    "ai_support.visual_endpoint_type": _D(
        "A second backend for image and video items, such as ollama_vision "
        "or yolo, used by the visual assistants (detection, pre-annotation, "
        "scene and keyframe help). Text items keep endpoint_type. Ignored "
        "when it names the same backend as endpoint_type",
        type="string", category=AI, example="ollama_vision",
        see_also=("ai_support.visual_ai_config",),
    ),
    "ai_support.visual_ai_config": _D(
        "Settings for the visual endpoint, with the same keys as ai_config "
        "(model, base_url, api_key, confidence_threshold, ...). Left out, "
        "the visual endpoint uses ai_config",
        type="object", category=AI, see_also=("ai_support.ai_config",),
    ),
    "ai_support.cache_config": _D(
        "Disk cache and prefetch for model replies, so an annotator does not "
        "wait for a generation the study has already paid for",
        type="object", category=AI,
    ),
    "chat_support": _D(
        "In-task chat with a model", type="object", category=AI,
    ),
    "chat_support.system_prompt": _D(
        "Overrides what the chat assistant is told. Takes a `template` string, "
        "which may interpolate `task_name`, `task_description`, "
        "`annotation_labels`, `instance_text` and `instance_id`. The default "
        "carries all of those and instructs the model not to name a label",
        type="object", category=AI,
    ),
    "active_learning": _D(
        "Order items by model uncertainty", type="object", category=AI,
        see_also=("assignment_strategy",),
    ),
    "active_learning.enabled": _D(
        "Turn active learning on. Also set `assignment_strategy: "
        "active_learning`, or nothing reorders",
        type="boolean", default=False, category=AI,
    ),
    "active_learning.classifier": _D(
        "The model that scores unlabeled items. `{name: ...}`, optionally with "
        "`hyperparameters`. `name` takes a short name (`logistic`, "
        "`random_forest`, `svm`) or a fully qualified import path such as "
        "`sklearn.linear_model.LogisticRegression`",
        type="object", category=AI,
    ),
    "active_learning.vectorizer": _D(
        "How items become features. `{name: ...}`, optionally with "
        "`hyperparameters`. `name` takes `tfidf`, `count` or "
        "`sentence-transformers`, or a fully qualified import path",
        type="object", category=AI,
    ),
    "active_learning.min_annotations_per_instance": _D(
        "How many annotations an item needs before it can be training data",
        type="integer", default=1, category=AI,
    ),
    "active_learning.min_instances_for_training": _D(
        "How many labeled items must exist before the first fit. Below this "
        "the cold-start strategy decides the order",
        type="integer", default=10, category=AI,
    ),
    "active_learning.max_instances_to_reorder": _D(
        "Cap on how many unlabeled items are ranked per pass. They are "
        "sampled, not taken from the head of the file",
        type="integer", category=AI,
    ),
    "active_learning.update_frequency": _D(
        "Retrain after this many new annotations",
        type="integer", default=5, category=AI,
    ),
    "active_learning.resolution_strategy": _D(
        "How several annotators\' labels become one training label: "
        "majority_vote, first, or unanimous",
        type="string", default="majority_vote", category=AI,
    ),
    "active_learning.random_sample_percent": _D(
        "Fraction of each reordered batch left random, so the queue keeps "
        "exploring instead of only exploiting the model",
        type="number", default=0.2, category=AI,
    ),
    "active_learning.schema_names": _D(
        "Which schemes are learned. Defaults to every scheme with something "
        "learnable to predict",
        type="array", category=AI,
    ),
    "active_learning.database": _D(
        "Ignored. Run history is recorded through the project database and "
        "needs no configuration",
        type="object", category=AI,
    ),
    "active_learning.model_persistence": _D(
        "Save fitted models to disk: `{enabled, save_directory, "
        "retention_count}`",
        type="object", category=AI,
    ),
    "active_learning.llm": _D(
        "Use a model rather than a classifier for cold start and confidence: "
        "`{enabled, endpoint_url, model_name}`",
        type="object", category=AI,
    ),
    "active_learning.query_strategy": _D(
        "What \"informative\" means: uncertainty, diversity, badge, bald or "
        "hybrid",
        type="string", default="uncertainty", category=AI,
    ),
    "active_learning.hybrid_weights": _D(
        "Weights for `query_strategy: hybrid`. Must sum to 1.0",
        type="object", default={"uncertainty": 0.7, "diversity": 0.3},
        category=AI,
    ),
    "active_learning.cold_start_strategy": _D(
        "How items are ordered before the first fit: random (the order they "
        "were loaded; nothing shuffles them) or llm (an LLM ranks them)",
        type="string", default="random", category=AI,
    ),
    "active_learning.consistency_samples": _D(
        "With confidence_method consistency: how many times the LLM is asked "
        "per item in LLM cold start. active_learning.llm.consistency_samples, "
        "when given, wins",
        type="integer", default=3, minimum=1, category=AI,
    ),
    "active_learning.confidence_method": _D(
        "How an LLM\'s confidence is read in LLM cold start: logprobs, "
        "verbalized or consistency. active_learning.llm.confidence_method, "
        "when given, wins",
        type="string", category=AI,
    ),
    "active_learning.classifier_params": _D(
        "Extra keyword arguments passed to the classifier constructor",
        type="object", category=AI,
    ),
    "active_learning.vectorizer_params": _D(
        "Extra keyword arguments passed to the vectorizer constructor. A YAML "
        "list for `ngram_range` is coerced to the tuple sklearn wants",
        type="object", category=AI,
    ),
    "active_learning.calibrate_probabilities": _D(
        "Calibrate the fitted model\'s probabilities, and keep the "
        "calibration only when it measurably helps",
        type="boolean", default=True, category=AI,
    ),
    "active_learning.bald_params": _D(
        "Ensemble size and bootstrap fraction for `query_strategy: bald`",
        type="object", default={"n_estimators": 5, "bootstrap_fraction": 0.8},
        category=AI,
    ),
    "active_learning.use_icl_ensemble": _D(
        "Blend in-context-learning predictions into the ranking",
        type="boolean", default=False, category=AI,
    ),
    "active_learning.icl_ensemble_params": _D(
        "How the ICL weight decays as real annotations accumulate",
        type="object", category=AI,
    ),
    "active_learning.annotation_routing": _D(
        "Not read: nothing routes items on model confidence, and the key is "
        "named at boot if set. Accepting machine labels above a confidence "
        "is a `labeling_engine` contract",
        type="boolean", default=False, category=AI,
    ),
    "active_learning.routing_thresholds": _D(
        "Not read; see `annotation_routing`",
        type="object", category=AI,
    ),
    "active_learning.classifier_name": _D(
        "Flat form of `classifier.name`",
        type="string", default="sklearn.linear_model.LogisticRegression",
        category=AI, see_also=("active_learning.classifier",),
    ),
    "active_learning.classifier_kwargs": _D(
        "Flat form of `classifier.hyperparameters`; merged with "
        "`classifier_params`",
        type="object", category=AI, see_also=("active_learning.classifier",),
    ),
    "active_learning.vectorizer_name": _D(
        "Flat form of `vectorizer.name`",
        type="string",
        default="sklearn.feature_extraction.text.TfidfVectorizer",
        category=AI, see_also=("active_learning.vectorizer",),
    ),
    "active_learning.vectorizer_kwargs": _D(
        "Flat form of `vectorizer.hyperparameters`; merged with "
        "`vectorizer_params`",
        type="object", category=AI, see_also=("active_learning.vectorizer",),
    ),
    "active_learning.cold_start_batch_size": _D(
        "How many unannotated items `cold_start_strategy: llm` samples for "
        "the LLM to score",
        type="integer", default=20, category=AI,
    ),
    "active_learning.model_persistence_enabled": _D(
        "Flat form of `model_persistence.enabled`",
        type="boolean", default=False, category=AI,
        see_also=("active_learning.model_persistence",),
    ),
    "active_learning.model_save_directory": _D(
        "Flat form of `model_persistence.save_directory`",
        type="string", category=AI,
        see_also=("active_learning.model_persistence",),
    ),
    "active_learning.model_retention_count": _D(
        "Flat form of `model_persistence.retention_count`",
        type="integer", default=2, category=AI,
        see_also=("active_learning.model_persistence",),
    ),
    "active_learning.llm_enabled": _D(
        "Flat form of `llm.enabled`",
        type="boolean", default=False, category=AI,
        see_also=("active_learning.llm",),
    ),
    "active_learning.llm_config": _D(
        "Flat form of the `llm` block",
        type="object", category=AI, see_also=("active_learning.llm",),
    ),
    "active_learning.verification_sample_rate": _D(
        "Not read, and named at boot if set. The auto-label spot-check rate "
        "is `icl_labeling.verification.sample_rate`",
        type="number", category=AI,
    ),

    "icl_labeling": _D(
        "In-context-learning labeler that builds few-shot prompts from "
        "high-confidence annotations already collected. Configured in four "
        "nested blocks, not as flat keys",
        type="object", category=AI,
    ),
    "icl_labeling.enabled": _D(
        "Turn the labeler on", type="boolean", default=False, category=AI,
    ),
    "icl_labeling.example_selection": _D(
        "Which annotations become few-shot examples",
        type="object", category=AI,
    ),
    "icl_labeling.example_selection.min_agreement_threshold": _D(
        "How much annotators must agree before an item can be an example",
        type="number", default=0.8, category=AI,
    ),
    "icl_labeling.example_selection.min_annotators_per_instance": _D(
        "How many annotators an item needs before it can be an example. The "
        "default of 2 makes the labeler inert on a study with "
        "`num_annotators_per_item: 1` -- no item can ever qualify",
        type="integer", default=2, category=AI,
    ),
    "icl_labeling.example_selection.max_examples_per_schema": _D(
        "Cap on few-shot examples per scheme",
        type="integer", default=10, category=AI,
    ),
    "icl_labeling.example_selection.refresh_interval_seconds": _D(
        "How often the example set is rebuilt from new annotations",
        type="integer", default=300, category=AI,
    ),
    "icl_labeling.llm_labeling": _D(
        "When and how much the model labels", type="object", category=AI,
    ),
    "icl_labeling.llm_labeling.batch_size": _D(
        "Instances per labeling batch", type="integer", default=20,
        category=AI,
    ),
    "icl_labeling.llm_labeling.trigger_threshold": _D(
        "New annotations needed before a batch runs", type="integer",
        default=5, category=AI,
    ),
    "icl_labeling.llm_labeling.confidence_threshold": _D(
        "Predictions below this are not kept", type="number", default=0.7,
        category=AI,
    ),
    "icl_labeling.llm_labeling.batch_interval_seconds": _D(
        "Minimum wait between batches", type="integer", default=600,
        category=AI,
    ),
    "icl_labeling.llm_labeling.max_total_labels": _D(
        "Hard cap on how many instances the model may label in total",
        type="integer", category=AI,
    ),
    "icl_labeling.llm_labeling.max_unlabeled_ratio": _D(
        "Largest share of the unlabeled pool the model may take",
        type="number", default=0.5, category=AI,
    ),
    "icl_labeling.llm_labeling.pause_on_low_accuracy": _D(
        "Stop labeling when verification says the model is wrong too often",
        type="boolean", default=True, category=AI,
    ),
    "icl_labeling.llm_labeling.min_accuracy_threshold": _D(
        "The accuracy below which labeling pauses", type="number",
        default=0.7, category=AI,
    ),
    "icl_labeling.verification": _D(
        "Blind human checking of the model\'s labels",
        type="object", category=AI,
    ),
    "icl_labeling.verification.enabled": _D(
        "Route a sample of model labels to annotators", type="boolean",
        default=True, category=AI,
    ),
    "icl_labeling.verification.sample_rate": _D(
        "Share of model-labeled instances sent for checking", type="number",
        default=0.2, category=AI,
    ),
    "icl_labeling.verification.selection_strategy": _D(
        "Which of them to check: low_confidence or random", type="string",
        default="low_confidence", category=AI,
    ),
    "icl_labeling.verification.mix_with_regular_assignments": _D(
        "Hand verification items out through the normal assignment queue, "
        "rather than only on request",
        type="boolean", default=True, category=AI,
    ),
    "icl_labeling.verification.assignment_mix_rate": _D(
        "Share of assignments that are verification items, when they are "
        "mixed in",
        type="number", default=0.2, category=AI,
    ),
    "icl_labeling.persistence": _D(
        "Where predictions are written", type="object", category=AI,
    ),
    "icl_labeling.persistence.predictions_file": _D(
        "Filename for the stored predictions, under the output directory",
        type="string", default="icl_predictions.json", category=AI,
    ),

    # ------------------------------------------------------------------ ui --
    "instance_display": _D(
        "How each item is rendered: one entry per field, with a type drawn from "
        "the display registry (text, image, audio, video, ...)",
        type="object", category=UI,
    ),
    "ui": _D(
        "Interface toggles. `ui.theme` (auto | light | dark, default auto) "
        "sets the annotator pages' theme: auto follows the browser and shows a "
        "toggle; light or dark gives every annotator that theme",
        type="object", category=UI),
    "ui_config": _D("Additional interface settings", type="object", category=UI),
    "ui_language": _D(
        "Interface language code", type="string", default="en", category=UI,
    ),
    # /admin/iaa agreement-drift strings. Every OTHER ui_language.* key
    # predates the coverage ratchet and sits on the legacy exemption list;
    # new ones are documented here so the published JSON Schema, the config
    # reference and describe_config_key all know about them.
    "ui_language.expcompare_not_comparable": _D(
        "Heading of the note on /datasets/experiments/compare that lists how an "
        "experiment was scored differently from the baseline (evaluator "
        "version, settings, judge, agent)",
        type="string",
        default="These experiments were scored differently from the baseline; "
                "compare them with care:",
        category=UI,
    ),
    # Admin login page (admin_login.html): the description, the two non-file
    # key-source hints and the key form's script messages.
    "ui_language.admin_login_description": _D(
        'Line under the heading of the admin login page (/admin without a key)',
        type="string", default='Enter the admin API key to open the dashboard.', category=UI,
    ),
    "ui_language.admin_login_help_config": _D(
        'Hint under the admin key field when the key is set by admin_api_key in the config; {name} becomes the config key in a <code> element',
        type="string", default="It is the {name} value in this project's config file.", category=UI,
    ),
    "ui_language.admin_login_help_env": _D(
        'Hint under the admin key field when the key comes from the POTATO_ADMIN_API_KEY environment variable; {name} becomes the variable name in a <code> element',
        type="string", default='It is the value of the {name} environment variable the server was started with.', category=UI,
    ),
    "ui_language.admin_login_verifying": _D(
        'Admin login button label while the key is being checked',
        type="string", default='Verifying key…', category=UI,
    ),
    "ui_language.admin_login_err_wrong_key": _D(
        'Admin login error when the server refuses the key (401/403)',
        type="string", default="That API key wasn't recognized. Check it against the source named below the field.", category=UI,
    ),
    "ui_language.admin_login_err_throttled": _D(
        'Admin login error after too many wrong keys (429)',
        type="string", default='Too many sign-in attempts. Wait a moment and try again.', category=UI,
    ),
    "ui_language.admin_login_err_server": _D(
        'Admin login error when the server fails (5xx)',
        type="string", default='Something went wrong on the server. Try again in a moment.', category=UI,
    ),
    "ui_language.admin_login_err_http": _D(
        'Admin login error for any other HTTP status; {status} is the status code',
        type="string", default='Sign-in failed (HTTP {status}). Try again.', category=UI,
    ),
    "ui_language.admin_login_err_network": _D(
        'Admin login error when the request does not reach the server',
        type="string", default="Couldn't reach the server. Check your connection and try again.", category=UI,
    ),
    # Admin pages localized 2026-12-14 (see plans/admin-pages-localization.md).
    "ui_language.admin_nav_aria": _D(
        "Accessible name of the admin dashboard's top navigation bar",
        type="string", default='Admin', category=UI,
    ),
    "ui_language.admin_subnav_aria": _D(
        "Accessible name of the admin dashboard's secondary navigation bar of analysis pages and tools",
        type="string", default='Admin pages', category=UI,
    ),
    "ui_language.admin_subnav_analysis": _D(
        "Heading of the Analysis link group in the admin dashboard's secondary navigation",
        type="string", default='Analysis', category=UI,
    ),
    "ui_language.admin_link_iaa": _D(
        'Secondary-navigation link on the admin dashboard to the inter-annotator agreement report',
        type="string", default='Agreement (IAA)', category=UI,
    ),
    "ui_language.admin_link_iaa_title": _D(
        "Tooltip of the admin dashboard's Agreement (IAA) navigation link",
        type="string", default='Inter-annotator agreement per schema, over items with 2+ annotators', category=UI,
    ),
    "ui_language.admin_link_adjudication": _D(
        'Secondary-navigation link on the admin dashboard to the adjudication page, shown when adjudication is enabled',
        type="string", default='Adjudication', category=UI,
    ),
    "ui_language.admin_link_adjudication_title": _D(
        "Tooltip of the admin dashboard's Adjudication navigation link",
        type="string", default='Resolve items where annotators disagreed', category=UI,
    ),
    "ui_language.admin_link_review": _D(
        'Secondary-navigation link on the admin dashboard to the review board, shown when the review workflow is enabled',
        type="string", default='Review board', category=UI,
    ),
    "ui_language.admin_link_review_title": _D(
        "Tooltip of the admin dashboard's Review board navigation link",
        type="string", default='Second-pass review of submitted annotations', category=UI,
    ),
    "ui_language.admin_link_triage": _D(
        'Secondary-navigation link on the admin dashboard to the triage queue, shown when triage is enabled',
        type="string", default='Triage queue', category=UI,
    ),
    "ui_language.admin_link_triage_title": _D(
        "Tooltip of the admin dashboard's Triage queue navigation link",
        type="string", default='Remaining items ranked by their quality signal', category=UI,
    ),
    "ui_language.admin_link_judge_alignment": _D(
        'Secondary-navigation link on the admin dashboard to the judge alignment page, shown when judge_alignment is enabled',
        type="string", default='Judge alignment', category=UI,
    ),
    "ui_language.admin_link_judge_alignment_title": _D(
        "Tooltip of the admin dashboard's Judge alignment navigation link",
        type="string", default='LLM judge versus human labels', category=UI,
    ),
    "ui_language.admin_link_rater_accuracy": _D(
        'Secondary-navigation link on the admin dashboard to the rater accuracy page, shown when adjudication is enabled',
        type="string", default='Rater accuracy', category=UI,
    ),
    "ui_language.admin_link_rater_accuracy_title": _D(
        "Tooltip of the admin dashboard's Rater accuracy navigation link",
        type="string", default='Each rater scored against the adjudicated labels', category=UI,
    ),
    "ui_language.admin_link_model_validation": _D(
        'Secondary-navigation link on the admin dashboard to the model validation page, shown when pre-annotation or model training is enabled',
        type="string", default='Model validation', category=UI,
    ),
    "ui_language.admin_link_model_validation_title": _D(
        "Tooltip of the admin dashboard's Model validation navigation link",
        type="string", default='A model scored against the annotators, with their agreement as the ceiling', category=UI,
    ),
    "ui_language.admin_link_labeling_engine": _D(
        'Secondary-navigation link on the admin dashboard to the labeling engine page, shown when labeling_engine is enabled',
        type="string", default='Labeling engine', category=UI,
    ),
    "ui_language.admin_link_labeling_engine_title": _D(
        "Tooltip of the admin dashboard's Labeling engine navigation link",
        type="string", default='Machine labels, the people who check them, and what is certified', category=UI,
    ),
    "ui_language.admin_link_integrity": _D(
        'Secondary-navigation link on the admin dashboard to the annotation integrity page, shown for tasks with categorical schemes',
        type="string", default='Annotation integrity', category=UI,
    ),
    "ui_language.admin_link_integrity_title": _D(
        "Tooltip of the admin dashboard's Annotation integrity navigation link",
        type="string", default='Per-annotator low-effort and LLM-copying signals', category=UI,
    ),
    "ui_language.admin_subnav_tools": _D(
        "Heading of the Tools link group in the admin dashboard's secondary navigation",
        type="string", default='Tools', category=UI,
    ),
    "ui_language.admin_link_datasets_title": _D(
        "Tooltip of the admin dashboard's Datasets & Experiments navigation link",
        type="string", default='Versioned eval datasets & experiment runs', category=UI,
    ),
    "ui_language.admin_link_judge_calibration_title": _D(
        "Tooltip of the admin dashboard's Judge Calibration navigation link",
        type="string", default='LLM-as-judge calibration', category=UI,
    ),
    "ui_language.admin_link_judge_calibration": _D(
        'Admin dashboard navigation link to the LLM-judge calibration page',
        type="string", default='Judge Calibration', category=UI,
    ),
    "ui_language.admin_link_automation_title": _D(
        "Tooltip of the admin dashboard's Automation navigation link",
        type="string", default='Filter→sample→action rules over incoming items', category=UI,
    ),
    "ui_language.admin_link_automation": _D(
        'Admin dashboard navigation link to the automation rules page',
        type="string", default='Automation', category=UI,
    ),
    "ui_language.admin_link_catalog_title": _D(
        "Tooltip of the admin dashboard's Catalog navigation link",
        type="string", default='Semantic search & dynamic slices over items', category=UI,
    ),
    "ui_language.admin_link_catalog": _D(
        'Admin dashboard navigation link to the item catalog (curation) page',
        type="string", default='Catalog', category=UI,
    ),
    "ui_language.admin_link_arena_title": _D(
        "Tooltip of the admin dashboard's Arena navigation link",
        type="string", default='Compare N models side by side on one prompt', category=UI,
    ),
    "ui_language.admin_link_arena": _D(
        'Admin dashboard navigation link to the model arena page',
        type="string", default='Arena', category=UI,
    ),
    "ui_language.admin_link_publish_title": _D(
        "Tooltip of the admin dashboard's Publish Dataset navigation link",
        type="string", default='Package & publish this dataset to HuggingFace, Zenodo, or a downloadable archive', category=UI,
    ),
    "ui_language.admin_link_publish": _D(
        'Admin dashboard navigation link to the dataset publishing page',
        type="string", default='Publish Dataset', category=UI,
    ),
    "ui_language.admin_tabs_aria": _D(
        "Accessible name of the admin dashboard's tab strip",
        type="string", default='Dashboard sections', category=UI,
    ),
    "ui_language.admin_tab_throughput": _D(
        "Label of the admin dashboard's Throughput tab",
        type="string", default='Throughput', category=UI,
    ),
    "ui_language.admin_tab_codes": _D(
        "Label of the admin dashboard's Codes tab, shown for tasks with span, multiselect or codebook schemes",
        type="string", default='Codes', category=UI,
    ),
    "ui_language.admin_tab_ai_influence": _D(
        "Label of the admin dashboard's AI influence tab, shown when an AI hold-out is configured",
        type="string", default='AI influence', category=UI,
    ),
    "ui_language.admin_tab_assist_arms": _D(
        "Label of the admin dashboard's Assistance arms tab, shown when assist_experiment is configured",
        type="string", default='Assistance arms', category=UI,
    ),
    "ui_language.admin_tab_reference_monitor": _D(
        "Label of the admin dashboard's Reference monitor tab",
        type="string", default='Reference monitor', category=UI,
    ),
    "ui_language.admin_tab_devices": _D(
        "Label of the admin dashboard's Devices tab",
        type="string", default='Devices', category=UI,
    ),
    "ui_language.admin_agreement_heading": _D(
        "Heading of the Agreement panel on the admin dashboard's Overview tab",
        type="string", default='Agreement', category=UI,
    ),
    "ui_language.admin_agreement_refresh_every": _D(
        'Note beside the Overview Agreement heading giving the refresh interval in seconds, before the first refresh',
        type="string", default='Updates every {n}\xa0s', category=UI,
    ),
    "ui_language.admin_agreement_full_report": _D(
        'Link from the Overview Agreement panel to the full inter-annotator agreement report',
        type="string", default='Full report →', category=UI,
    ),
    "ui_language.admin_loading_ellipsis": _D(
        'Placeholder in the Overview Agreement panel while agreement figures load',
        type="string", default='Loading…', category=UI,
    ),
    "ui_language.admin_btn_refresh_data": _D(
        'Refresh button on the Annotators, Questions, Devices, Behavioral and Crowdsourcing tabs of the admin dashboard',
        type="string", default='Refresh Data', category=UI,
    ),
    "ui_language.admin_filter_annotator_placeholder": _D(
        'Placeholder of the annotator filter box on the admin Instances tab',
        type="string", default='Annotator', category=UI,
    ),
    "ui_language.admin_filter_annotator_aria": _D(
        'Accessible name of the annotator filter box on the admin Instances tab',
        type="string", default='Only items this annotator annotated', category=UI,
    ),
    "ui_language.admin_filter_label_placeholder": _D(
        'Placeholder of the label filter box on the admin Instances tab',
        type="string", default='Label (scheme::label)', category=UI,
    ),
    "ui_language.admin_filter_label_aria": _D(
        'Accessible name of the label filter box on the admin Instances tab',
        type="string", default='Only items where someone chose this label', category=UI,
    ),
    "ui_language.admin_filter_disagreement_placeholder": _D(
        'Placeholder of the minimum-disagreement filter box on the admin Instances tab',
        type="string", default='Disagreement ≥', category=UI,
    ),
    "ui_language.admin_filter_disagreement_aria": _D(
        'Accessible name of the minimum-disagreement filter box on the admin Instances tab',
        type="string", default='Only items whose label disagreement is at least this (0 to 1)', category=UI,
    ),
    "ui_language.admin_btn_refresh": _D(
        'Refresh button on the admin Instances tab',
        type="string", default='Refresh', category=UI,
    ),
    "ui_language.admin_th_most_frequent_label_title": _D(
        'Tooltip of the Most Frequent Label column header on the admin Instances tab',
        type="string", default='The most common answer to each question, with how many of the annotators gave it', category=UI,
    ),
    "ui_language.admin_th_disagreement_title": _D(
        'Tooltip of the Disagreement column header on the admin Instances tab, defining the measure',
        type="string", default='Share of annotations that did not pick the most common answer, pooled over all questions: 0 is unanimous, values near 1 mean the votes are spread out.', category=UI,
    ),
    "ui_language.admin_section_devices": _D(
        'Heading of the device summary card on the admin Devices tab',
        type="string", default='Annotator Devices', category=UI,
    ),
    "ui_language.admin_th_last_device": _D(
        "Column header for each annotator's most recent device type on the admin Devices tab",
        type="string", default='Last Device', category=UI,
    ),
    "ui_language.admin_th_mobile_visits": _D(
        'Column header for the count of phone visits on the admin Devices tab',
        type="string", default='Mobile Visits', category=UI,
    ),
    "ui_language.admin_th_tablet_visits": _D(
        'Column header for the count of tablet visits on the admin Devices tab',
        type="string", default='Tablet Visits', category=UI,
    ),
    "ui_language.admin_th_desktop_visits": _D(
        'Column header for the count of desktop visits on the admin Devices tab',
        type="string", default='Desktop Visits', category=UI,
    ),
    "ui_language.admin_th_pocket_visits": _D(
        'Column header for the count of visits to the mobile (Pocket) interface on the admin Devices tab',
        type="string", default='Mobile UI Visits', category=UI,
    ),
    "ui_language.admin_th_last_seen": _D(
        "Column header for each annotator's last visit time on the admin Devices tab",
        type="string", default='Last Seen', category=UI,
    ),
    "ui_language.admin_section_writing_process": _D(
        'Heading of the Writing Process panel on the admin Behavioral tab, shown when keystroke logging is enabled',
        type="string", default='Writing Process', category=UI,
    ),
    "ui_language.admin_section_authenticity": _D(
        'Heading of the Authenticity panel on the admin Behavioral tab, shown when authenticity tracking is enabled',
        type="string", default='Authenticity', category=UI,
    ),
    "ui_language.admin_loading": _D(
        'Placeholder shown on several admin dashboard tabs and panels while their data loads',
        type="string", default='Loading...', category=UI,
    ),
    "ui_language.admin_emb_instance_preview": _D(
        'Heading of the instance preview card on the admin Embeddings tab',
        type="string", default='INSTANCE PREVIEW', category=UI,
    ),
    "ui_language.admin_emb_hover_hint": _D(
        "Initial text of the admin Embeddings tab's preview card, before a point is hovered",
        type="string", default='Hover over a point to see details', category=UI,
    ),
    "ui_language.admin_emb_selection_queue": _D(
        'Heading of the selection queue card on the admin Embeddings tab',
        type="string", default='SELECTION QUEUE', category=UI,
    ),
    "ui_language.admin_emb_select_hint": _D(
        "Empty-state line of the admin Embeddings tab's selection queue, explaining how to select points",
        type="string", default='Use lasso or box selection to select points', category=UI,
    ),
    "ui_language.admin_emb_select_note": _D(
        "Second empty-state line of the admin Embeddings tab's selection queue, saying what selection does",
        type="string", default='Selected items will be prioritized for annotation', category=UI,
    ),
    "ui_language.admin_emb_controls": _D(
        'Heading of the controls card on the admin Embeddings tab',
        type="string", default='CONTROLS', category=UI,
    ),
    "ui_language.admin_emb_refresh": _D(
        'Button on the admin Embeddings tab that recomputes the visualization',
        type="string", default='Refresh Visualization', category=UI,
    ),
    "ui_language.admin_bws_loading": _D(
        'Placeholder on the admin BWS Scoring tab while its summary loads',
        type="string", default='Loading BWS scoring data...', category=UI,
    ),
    "ui_language.admin_bws_help": _D(
        'Help paragraph on the admin BWS Scoring tab; {name} is the Python package name, shown as code',
        type="string", default='Compute item scores from best-worst annotations. Counting is the default method (no dependencies). Bradley-Terry and Plackett-Luce require the {name} package.', category=UI,
    ),
    "ui_language.admin_bws_click_generate": _D(
        'Empty-state row of the BWS scores table before scores have been generated',
        type="string", default='Click "Generate Scores" to compute BWS scores', category=UI,
    ),
    "ui_language.admin_tp_heading": _D(
        "Heading of the admin Throughput tab's introduction card",
        type="string", default='How fast is the work going?', category=UI,
    ),
    "ui_language.admin_tp_help": _D(
        'Introduction paragraph of the admin Throughput tab, defining active time, first-pass approval and rework',
        type="string", default="Active time is measured from each annotator's own interaction events, with gaps longer than five minutes capped so an idle tab does not count as work. Only saved items count. When the review workflow is on, first-pass approval is the share of an annotator's reviewed items that were finished without being sent back, and rework is the share sent back at least once.", category=UI,
    ),
    "ui_language.admin_codes_heading": _D(
        "Heading of the admin Codes tab's introduction card",
        type="string", default='Which codes go together, and where?', category=UI,
    ),
    "ui_language.admin_codes_help": _D(
        'Introduction paragraph of the admin Codes tab; {mode} is the emphasised name of the overlapping-spans mode',
        type="string", default="Co-occurrence counts the items on which two codes both appear. In {mode} mode it counts only items where one coder's spans of the two codes overlap. Each item counts once per pair, however many coders applied it. The crosstab counts the items carrying each code for each value of an item or case attribute.", category=UI,
    ),
    "ui_language.admin_codes_help_mode": _D(
        'Emphasised name of the overlapping-spans mode inside the admin Codes tab introduction',
        type="string", default='overlapping spans', category=UI,
    ),
    "ui_language.admin_codes_scheme_label": _D(
        'Label of the scheme picker on the admin Codes tab',
        type="string", default='Scheme', category=UI,
    ),
    "ui_language.admin_codes_all_schemes": _D(
        "Option of the admin Codes tab's scheme picker that includes every scheme",
        type="string", default='All schemes', category=UI,
    ),
    "ui_language.admin_codes_show_label": _D(
        'Label of the counts-or-percentages picker on the admin Codes tab',
        type="string", default='Show', category=UI,
    ),
    "ui_language.admin_codes_opt_counts": _D(
        "Option of the admin Codes tab's display picker that shows raw counts",
        type="string", default='Counts', category=UI,
    ),
    "ui_language.admin_codes_opt_percentages": _D(
        "Option of the admin Codes tab's display picker that shows percentages",
        type="string", default='Percentages', category=UI,
    ),
    "ui_language.admin_codes_cooc_heading": _D(
        'Heading of the co-occurrence section on the admin Codes tab',
        type="string", default='Co-occurrence', category=UI,
    ),
    "ui_language.admin_codes_cooc_mode_aria": _D(
        'Accessible name of the co-occurrence mode toggle on the admin Codes tab',
        type="string", default='Co-occurrence mode', category=UI,
    ),
    "ui_language.admin_codes_mode_item": _D(
        'Co-occurrence mode button on the admin Codes tab that counts codes on the same item',
        type="string", default='Same item', category=UI,
    ),
    "ui_language.admin_codes_mode_overlap": _D(
        'Co-occurrence mode button on the admin Codes tab that counts only overlapping spans',
        type="string", default='Overlapping spans', category=UI,
    ),
    "ui_language.admin_codes_agree_heading": _D(
        'Heading (and table caption) of the agreement-by-code section on the admin Codes tab',
        type="string", default='Agreement by code', category=UI,
    ),
    "ui_language.admin_codes_coder_a": _D(
        'Label of the first coder picker in the agreement and comparison sections of the admin Codes tab',
        type="string", default='Coder A', category=UI,
    ),
    "ui_language.admin_codes_all_coders": _D(
        "Option of the admin Codes tab's coder pickers that includes every coder",
        type="string", default='All coders', category=UI,
    ),
    "ui_language.admin_codes_coder_b": _D(
        'Label of the second coder picker in the agreement and comparison sections of the admin Codes tab',
        type="string", default='Coder B', category=UI,
    ),
    "ui_language.admin_codes_agree_help": _D(
        'Explanation under the agreement-by-code heading on the admin Codes tab of how each measure is computed',
        type="string", default="Each code is scored over the items two or more coders saved. A span code's units are characters; a whole-item code's units are items. κ is Cohen's kappa averaged over coder pairs, α is Krippendorff's alpha over all coders, and overlap is the share of characters (or items) either coder coded that both coded. Percent agreement counts uncoded text as agreement, so it runs high for a code that covers little of the text.", category=UI,
    ),
    "ui_language.admin_codes_compare_heading": _D(
        'Heading of the compare-two-coders section on the admin Codes tab',
        type="string", default='Compare two coders', category=UI,
    ),
    "ui_language.admin_codes_btn_compare": _D(
        'Button that runs the two-coder comparison on the admin Codes tab',
        type="string", default='Compare', category=UI,
    ),
    "ui_language.admin_codes_compare_hint": _D(
        'Initial note of the compare-two-coders section on the admin Codes tab',
        type="string", default='Pick two coders to list the items they both saved, most different first.', category=UI,
    ),
    "ui_language.admin_codes_xtab_heading": _D(
        'Heading of the codes-by-attribute crosstab section on the admin Codes tab',
        type="string", default='Codes by attribute', category=UI,
    ),
    "ui_language.admin_codes_attribute_label": _D(
        'Label of the attribute box in the crosstab section of the admin Codes tab',
        type="string", default='Attribute', category=UI,
    ),
    "ui_language.admin_codes_attribute_placeholder": _D(
        'Placeholder of the attribute box in the crosstab section of the admin Codes tab',
        type="string", default='e.g. site', category=UI,
    ),
    "ui_language.admin_codes_btn_show": _D(
        'Button that shows the crosstab, and the per-row button that opens one item in the comparison, on the admin Codes tab',
        type="string", default='Show', category=UI,
    ),
    "ui_language.admin_codes_xtab_hint": _D(
        'Initial note of the crosstab section on the admin Codes tab',
        type="string", default='Pick an item or case attribute to tabulate codes against.', category=UI,
    ),
    "ui_language.admin_ai_heading": _D(
        "Heading of the admin AI influence tab's introduction card",
        type="string", default='Did AI assistance change the answers?', category=UI,
    ),
    "ui_language.admin_ai_help": _D(
        'Introduction paragraph of the admin AI influence tab; {name} is the config key, shown as code',
        type="string", default="A random share of each annotator's items ({name}) showed no AI assistance. Each scheme compares those answers with the assisted ones: how often they match the model's own answer, how often they match gold where there is one, and how much annotators agree within each group. Higher model agreement with assistance, without higher gold accuracy, is the signature of anchoring.", category=UI,
    ),
    "ui_language.admin_arms_heading": _D(
        "Heading of the admin Assistance arms tab's introduction card",
        type="string", default='Which kind of assistance helped?', category=UI,
    ),
    "ui_language.admin_arms_help": _D(
        'Introduction paragraph of the admin Assistance arms tab; {name} is the config key, shown as code',
        type="string", default="Each annotator's items are split into the arms of {name}. For each scheme the arms are compared on how often answers match the decision model, separately for items where the model agreed with the unassisted majority and items where it did not, and on accuracy against that majority. Matching the model more only where it is right is help; matching it more where it is wrong is over-reliance.", category=UI,
    ),
    "ui_language.admin_ref_heading": _D(
        "Heading of the admin Reference monitor tab's introduction card",
        type="string", default='Annotators against a fixed reference model', category=UI,
    ),
    "ui_language.admin_ref_help": _D(
        'Introduction paragraph of the admin Reference monitor tab, explaining the rate, interval and flags',
        type="string", default='Each row is one annotator\'s share of answers the study\'s calibrated model was confident were wrong (it gave their label almost no chance and another label a high one), counted only on answers given before any AI assistance. The interval stays valid however often you look. A flag means "look at these items", not a verdict: the model can be the one that is wrong.', category=UI,
    ),
    "ui_language.admin_mace_loading": _D(
        'Placeholder on the admin MACE tab while its summary loads',
        type="string", default='Loading MACE data...', category=UI,
    ),
    "ui_language.admin_mace_btn_run": _D(
        'Button on the admin MACE tab that runs MACE now',
        type="string", default='Run MACE', category=UI,
    ),
    "ui_language.admin_mace_help": _D(
        'Explanation under the Annotator Competence heading on the admin MACE tab',
        type="string", default="MACE estimates each annotator's reliability (0 = random guessing, 1 = always correct).", category=UI,
    ),
    "ui_language.admin_mace_click_run": _D(
        'Empty-state row of the MACE competence table before MACE has run',
        type="string", default='Click "Run MACE" to compute scores', category=UI,
    ),
    "ui_language.admin_no_limit": _D(
        'Checkbox label for an unlimited cap in the admin Configuration form, and the value shown wherever a cap is unlimited',
        type="string", default='No limit', category=UI,
    ),
    "ui_language.admin_cfg_user_limit_locked": _D(
        'Note under the per-user limit field in the admin Configuration form when per_annotator_quota.default sets it; {name} is the config key, shown as code',
        type="string", default="Set by {name} in the config, which overrides this field. Change one annotator's limit on the Annotators tab, or remove the quota default and restart.", category=UI,
    ),
    "ui_language.admin_err_api_status": _D(
        'Error shown when an admin API request fails without a reason from the server; {status} is the HTTP status code',
        type="string", default='API request failed: {status}', category=UI,
    ),
    "ui_language.admin_stat_items": _D(
        'Label of the item count in the admin Overview summary and the Authenticity panel',
        type="string", default='Items', category=UI,
    ),
    "ui_language.admin_sum_items_sub": _D(
        'Sub-line under the Overview item count: how many items have annotations and the percentage',
        type="string", default='{n} annotated ({pct}%)', category=UI,
    ),
    "ui_language.admin_sum_annotations": _D(
        'Label of the annotation count in the admin Overview summary',
        type="string", default='Annotations', category=UI,
    ),
    "ui_language.admin_sum_annotations_sub": _D(
        'Sub-line under the Overview annotation count: average annotations per item',
        type="string", default='{n} per item', category=UI,
    ),
    "ui_language.admin_stat_annotators": _D(
        'Label of an annotator count on the admin Overview summary, the Writing Process and Authenticity panels, and the MACE tab',
        type="string", default='Annotators', category=UI,
    ),
    "ui_language.admin_sum_annotators_sub": _D(
        'Sub-line under the Overview annotator count: how many are in the annotation phase and how many have finished',
        type="string", default='{active} in annotation phase · {finished} finished', category=UI,
    ),
    "ui_language.admin_sum_working_time": _D(
        'Label of the total working time in the admin Overview summary',
        type="string", default='Working time', category=UI,
    ),
    "ui_language.admin_sum_working_time_sub": _D(
        'Sub-line under the Overview working time, saying it is summed over annotators',
        type="string", default='summed over annotators', category=UI,
    ),
    "ui_language.admin_sum_open_issues": _D(
        'Label of the open-issue count in the admin Overview summary, shown when memos are enabled',
        type="string", default='Open issues', category=UI,
    ),
    "ui_language.admin_sum_open_issues_sub": _D(
        'Sub-line under the Overview open-issue count: how many were resolved and where issues are raised',
        type="string", default='{n} resolved · raised from the Notes panel', category=UI,
    ),
    "ui_language.admin_sum_over_collected": _D(
        'Label of the over-collected item count in the admin Overview summary',
        type="string", default='Over-collected', category=UI,
    ),
    "ui_language.admin_sum_over_collected_sub": _D(
        'Sub-line under the Overview over-collected count, explaining what it counts',
        type="string", default='items with more annotations than the per-item cap', category=UI,
    ),
    "ui_language.admin_sysinfo_task_name": _D(
        'Row label in the Overview System Information list for the task name',
        type="string", default='Task name', category=UI,
    ),
    "ui_language.admin_sysinfo_max_per_user": _D(
        'Row label in the Overview System Information list for the per-user cap; also names that field in Configuration form errors',
        type="string", default='Max annotations per user', category=UI,
    ),
    "ui_language.admin_sysinfo_max_per_item": _D(
        'Row label in the Overview System Information list for the per-item cap; also names that field in Configuration form errors',
        type="string", default='Max annotations per item', category=UI,
    ),
    "ui_language.admin_sysinfo_assignment_strategy": _D(
        'Row label in the Overview System Information list for the assignment strategy',
        type="string", default='Assignment strategy', category=UI,
    ),
    "ui_language.admin_sysinfo_debug_mode": _D(
        'Row label in the Overview System Information list for debug mode',
        type="string", default='Debug mode', category=UI,
    ),
    "ui_language.admin_enabled": _D(
        'Value of the Debug mode row in the Overview System Information list when debug mode is on',
        type="string", default='Enabled', category=UI,
    ),
    "ui_language.admin_disabled": _D(
        'Value of the Debug mode row in the Overview System Information list when debug mode is off',
        type="string", default='Disabled', category=UI,
    ),
    "ui_language.admin_agreement_updated": _D(
        'Note beside the Overview Agreement heading after each refresh: the time of the last load and the refresh interval in seconds',
        type="string", default='Updated {time} · every {n}\xa0s', category=UI,
    ),
    "ui_language.admin_agr_no_schemes": _D(
        'Empty state of the Overview Agreement panel when the task has no annotation schemes',
        type="string", default='This task has no annotation schemes to compare.', category=UI,
    ),
    "ui_language.admin_agr_no_overlap": _D(
        'Empty state of the Overview Agreement panel when no item has two or more annotators',
        type="string", default='No item has two or more annotators yet, so there is nothing to compare. Agreement appears here once items are annotated by more than one person.', category=UI,
    ),
    "ui_language.admin_agr_th_schema": _D(
        'Column header for the schema name in the Overview Agreement table',
        type="string", default='Schema', category=UI,
    ),
    "ui_language.admin_agr_th_measure": _D(
        'Column header for the agreement measure in the Overview Agreement table',
        type="string", default='Measure', category=UI,
    ),
    "ui_language.admin_th_items": _D(
        'Column header for an item count in the Overview Agreement, Throughput and Authenticity tables',
        type="string", default='Items', category=UI,
    ),
    "ui_language.admin_agr_not_computable": _D(
        "Placeholder in the Overview Agreement table's Measure column when a schema has no computable measure yet",
        type="string", default='Not computable yet', category=UI,
    ),
    "ui_language.admin_agr_failed": _D(
        "Message in the Overview Agreement panel when agreement could not be computed; {error} is the server's reason",
        type="string", default='Agreement could not be computed: {error}. The full report at /admin/iaa may say more.', category=UI,
    ),
    "ui_language.admin_err_devices": _D(
        'Error toast when the admin Devices tab fails to load',
        type="string", default='Failed to load device data', category=UI,
    ),
    "ui_language.admin_dev_routing_on": _D(
        'Routing note on the admin Devices tab when touch devices are sent to the Pocket interface',
        type="string", default='Touch devices are auto-routed to the mobile interface (/pocket).', category=UI,
    ),
    "ui_language.admin_dev_routing_capable": _D(
        'Routing note on the admin Devices tab when the task could use Pocket Mode but it is off',
        type="string", default='Task is Pocket-capable, but Pocket Mode is not enabled — phones get the regular page, which works by touch.', category=UI,
    ),
    "ui_language.admin_dev_routing_not_touch": _D(
        'Routing note on the admin Devices tab when the task has annotation types not verified for touch',
        type="string", default='This task includes annotation types not verified for touch; phone and tablet visitors see a warning recommending a desktop browser.', category=UI,
    ),
    "ui_language.admin_dev_routing_regular": _D(
        'Routing note on the admin Devices tab when phones use the regular page and Pocket Mode cannot host the task',
        type="string", default='Phones get the regular page, which works by touch for every type in this task. Pocket Mode cannot host it.', category=UI,
    ),
    "ui_language.admin_dev_touch_summary": _D(
        'Summary line on the admin Devices tab; {touch} and {seen} are bold counts of touch-device users and all users seen',
        type="string", default='{touch} of {seen} users seen so far have visited from a phone or tablet.', category=UI,
    ),
    "ui_language.admin_dev_no_visits": _D(
        'Empty-state row of the admin Devices table when no visits are recorded',
        type="string", default='No visits recorded yet.', category=UI,
    ),
    "ui_language.admin_machine_annotator_title": _D(
        'Tooltip of the badge marking a machine annotator on the admin Annotators tab',
        type="string", default='A declared machine annotator, kept apart from people in agreement and quality reports', category=UI,
    ),
    "ui_language.admin_machine_annotator": _D(
        'Badge text marking a declared machine annotator on the admin Annotators tab',
        type="string", default='machine', category=UI,
    ),
    "ui_language.admin_value_na_upper": _D(
        'Placeholder (N/A) in admin tables where a time, rate or ID is not available',
        type="string", default='N/A', category=UI,
    ),
    "ui_language.admin_quota_aria": _D(
        'Accessible name of the per-annotator max-instances field on the admin Annotators tab; {user} is the annotator',
        type="string", default='Max instances for {user}', category=UI,
    ),
    "ui_language.admin_quota_set": _D(
        "Button that saves an annotator's max-instances value on the admin Annotators tab",
        type="string", default='Set', category=UI,
    ),
    "ui_language.admin_quota_invalid": _D(
        'Error toast when a max-instances value on the Annotators tab is not a whole number; {user} is the annotator',
        type="string", default='Max instances for {user} must be a whole number, or empty for no limit.', category=UI,
    ),
    "ui_language.admin_quota_not_saved": _D(
        'Reason used in the max-instances failure toast when the server gives none',
        type="string", default='not saved', category=UI,
    ),
    "ui_language.admin_quota_desc_unlimited": _D(
        'How an unlimited max-instances value is described inside the change confirmation toasts',
        type="string", default='no limit', category=UI,
    ),
    "ui_language.admin_quota_desc_n": _D(
        'How a max-instances value is described inside the change confirmation toasts; {n} is the limit',
        type="string", default='{n} instances', category=UI,
    ),
    "ui_language.admin_quota_changed_clamped": _D(
        "Confirmation toast after changing an annotator's max instances when the server raised it to the count already annotated",
        type="string", default='{user}: {from} → {to} (not below the {n} already annotated).', category=UI,
    ),
    "ui_language.admin_quota_changed": _D(
        "Confirmation toast after changing an annotator's max instances on the Annotators tab; {from} and {to} are the old and new limits",
        type="string", default='{user}: {from} → {to}.', category=UI,
    ),
    "ui_language.admin_blocked_gold": _D(
        "Badge on an annotator's row in the Annotators tab when gold accuracy blocked them",
        type="string", default='blocked: gold accuracy', category=UI,
    ),
    "ui_language.admin_blocked_attention": _D(
        "Badge on an annotator's row in the Annotators tab when attention checks blocked them",
        type="string", default='blocked: attention checks', category=UI,
    ),
    "ui_language.admin_unblock": _D(
        "Button that lifts a quality-control block on an annotator's row",
        type="string", default='Unblock', category=UI,
    ),
    "ui_language.admin_unblock_confirm": _D(
        "The Unblock button after one click, asking for a second to confirm",
        type="string", default='Confirm unblock', category=UI,
    ),
    "ui_language.admin_unblock_aria": _D(
        "Screen-reader label of the Unblock button; {user} is the annotator",
        type="string", default='Lift the quality-control block on {user}', category=UI,
    ),
    "ui_language.admin_unblock_done": _D(
        "Toast after an unblock; {user} is the annotator",
        type="string", default='{user} can annotate again.', category=UI,
    ),
    "ui_language.admin_unblock_failed": _D(
        "Error after a failed unblock; {user} is the annotator, {error} the reason",
        type="string", default='Could not unblock {user}: {error}', category=UI,
    ),
    "ui_language.admin_undo": _D(
        "Undo button in the confirmation toast after changing an annotator's max instances",
        type="string", default='Undo', category=UI,
    ),
    "ui_language.admin_quota_undone": _D(
        'Toast after undoing a max-instances change; {value} is the restored limit',
        type="string", default='{user}: back to {value}.', category=UI,
    ),
    "ui_language.admin_quota_failed": _D(
        "Error toast when changing an annotator's max instances fails; {error} is the reason",
        type="string", default='Could not change max instances for {user}: {error}', category=UI,
    ),
    "ui_language.admin_inst_open_adjudication": _D(
        'Tooltip of the disagreement link that opens an item in adjudication on the admin Instances tab',
        type="string", default='Open this item in adjudication', category=UI,
    ),
    "ui_language.admin_inst_no_cap_title": _D(
        'Tooltip of the No limit value in the Instances completion column for items without an annotator cap',
        type="string", default='This item has no annotator cap, so it is never complete', category=UI,
    ),
    "ui_language.admin_none": _D(
        'Value of the Annotators column on the admin Instances tab when nobody has annotated the item',
        type="string", default='None', category=UI,
    ),
    "ui_language.admin_pagination_info": _D(
        'Pagination line under the admin Instances table',
        type="string", default='Showing page {page} of {pages} ({total} total)', category=UI,
    ),
    "ui_language.admin_q_no_schemas": _D(
        'Empty state of the admin Questions tab when the task has no annotation schemes',
        type="string", default='No annotation schemas found. Please check your configuration.', category=UI,
    ),
    "ui_language.admin_stat_total_annotations": _D(
        'Stat label on each Questions card and each Crowdsourcing platform card',
        type="string", default='Total Annotations', category=UI,
    ),
    "ui_language.admin_stat_items_with_annotations": _D(
        'Stat label on each card of the admin Questions tab',
        type="string", default='Items with Annotations', category=UI,
    ),
    "ui_language.admin_q_unsupported_viz": _D(
        'Message on a Questions card whose chart type the page cannot draw; {type} is the type name',
        type="string", default='Unsupported visualization type: {type}', category=UI,
    ),
    "ui_language.admin_q_response_distribution": _D(
        'Chart heading on a Questions card for single-choice schemes',
        type="string", default='Response Distribution', category=UI,
    ),
    "ui_language.admin_q_most_common": _D(
        'Bold label before the most common answer on a Questions card',
        type="string", default='Most common:', category=UI,
    ),
    "ui_language.admin_q_times": _D(
        'Most common answer and how many times it was chosen, after the Most common label on a Questions card',
        type="string", default='{value} ({n} times)', category=UI,
    ),
    "ui_language.admin_q_agreement_score": _D(
        'Bold label before the agreement percentage on a Questions card',
        type="string", default='Agreement score:', category=UI,
    ),
    "ui_language.admin_q_value_distribution": _D(
        'Chart heading on a Questions card for numeric schemes',
        type="string", default='Value Distribution', category=UI,
    ),
    "ui_language.admin_q_mean": _D(
        'Stat label for the mean on a Questions card for numeric schemes',
        type="string", default='Mean', category=UI,
    ),
    "ui_language.admin_q_median": _D(
        'Stat label for the median on a Questions card for numeric schemes',
        type="string", default='Median', category=UI,
    ),
    "ui_language.admin_q_range": _D(
        'Stat label for the value range on a Questions card for numeric schemes',
        type="string", default='Range', category=UI,
    ),
    "ui_language.admin_q_std_dev": _D(
        'Stat label for the standard deviation on a Questions card for numeric schemes',
        type="string", default='Std Dev', category=UI,
    ),
    "ui_language.admin_q_text_analysis": _D(
        'Heading on a Questions card for free-text schemes',
        type="string", default='Text Analysis', category=UI,
    ),
    "ui_language.admin_q_avg_length": _D(
        'Stat label for average response length in characters on a Questions card for free-text schemes',
        type="string", default='Avg Length (chars)', category=UI,
    ),
    "ui_language.admin_q_avg_words": _D(
        'Stat label for average word count on a Questions card for free-text schemes',
        type="string", default='Avg Words', category=UI,
    ),
    "ui_language.admin_q_length_range": _D(
        'Stat label for the response length range on a Questions card for free-text schemes',
        type="string", default='Length Range', category=UI,
    ),
    "ui_language.admin_q_empty_responses": _D(
        'Stat label for the count of empty responses on a Questions card for free-text schemes',
        type="string", default='Empty Responses', category=UI,
    ),
    "ui_language.admin_q_common_words": _D(
        'Heading of the most common words list on a Questions card for free-text schemes',
        type="string", default='Most Common Words', category=UI,
    ),
    "ui_language.admin_q_span_analysis": _D(
        'Heading on a Questions card for span schemes',
        type="string", default='Span Analysis', category=UI,
    ),
    "ui_language.admin_q_avg_spans": _D(
        'Stat label for average spans per item on a Questions card for span schemes',
        type="string", default='Avg Spans per Item', category=UI,
    ),
    "ui_language.admin_q_items_with_spans": _D(
        'Stat label for items with at least one span on a Questions card for span schemes',
        type="string", default='Items with Spans', category=UI,
    ),
    "ui_language.admin_q_span_range": _D(
        'Stat label for the range of spans per item on a Questions card for span schemes',
        type="string", default='Span Range', category=UI,
    ),
    "ui_language.admin_q_total_spans": _D(
        'Stat label for the total span count on a Questions card for span schemes',
        type="string", default='Total Spans', category=UI,
    ),
    "ui_language.admin_q_label_frequency": _D(
        'Chart heading on a Questions card for multiselect schemes',
        type="string", default='Label Frequency', category=UI,
    ),
    "ui_language.admin_q_avg_labels": _D(
        'Bold label before the average number of labels per answer on a Questions card for multiselect schemes',
        type="string", default='Average labels per answer:', category=UI,
    ),
    "ui_language.admin_q_most_common_labels": _D(
        'Bold label before the list of most common labels on a Questions card for multiselect schemes',
        type="string", default='Most common labels:', category=UI,
    ),
    "ui_language.admin_q_chosen_together": _D(
        'Heading of the list of label pairs chosen together on a Questions card for multiselect schemes',
        type="string", default='Chosen together', category=UI,
    ),
    "ui_language.admin_q_n_answers_one": _D(
        'Count of answers for a label pair in the Chosen together list, singular form',
        type="string", default='{n} answer', category=UI,
    ),
    "ui_language.admin_q_n_answers_other": _D(
        'Count of answers for a label pair in the Chosen together list, plural form',
        type="string", default='{n} answers', category=UI,
    ),
    "ui_language.admin_crowd_panel_unavailable": _D(
        'Error in the Prolific study panel on the Crowdsourcing tab when it cannot load; {error} is the reason',
        type="string", default='Prolific study panel unavailable: {error}', category=UI,
    ),
    "ui_language.admin_crowd_approve": _D(
        'Button that approves one Prolific submission in the Crowdsourcing study panel',
        type="string", default='Approve', category=UI,
    ),
    "ui_language.admin_crowd_reject": _D(
        'Button that rejects one Prolific submission in the Crowdsourcing study panel',
        type="string", default='Reject', category=UI,
    ),
    "ui_language.admin_crowd_study_title": _D(
        'Heading of the Prolific study panel on the Crowdsourcing tab; {name} is the study name or ID',
        type="string", default='Prolific Study: {name}', category=UI,
    ),
    "ui_language.admin_crowd_status_label": _D(
        'Label before the study status in the Prolific study panel',
        type="string", default='Status:', category=UI,
    ),
    "ui_language.admin_crowd_places": _D(
        'Places taken out of places available, in the Prolific study panel',
        type="string", default='Places: {taken}/{total}', category=UI,
    ),
    "ui_language.admin_crowd_reward": _D(
        'Study reward in the Prolific study panel',
        type="string", default='Reward: {reward}', category=UI,
    ),
    "ui_language.admin_crowd_publish": _D(
        'Button that publishes the Prolific study',
        type="string", default='Publish', category=UI,
    ),
    "ui_language.admin_crowd_pause": _D(
        'Button that pauses the Prolific study',
        type="string", default='Pause', category=UI,
    ),
    "ui_language.admin_crowd_start": _D(
        'Button that starts the Prolific study',
        type="string", default='Start', category=UI,
    ),
    "ui_language.admin_crowd_stop": _D(
        'Button that stops the Prolific study',
        type="string", default='Stop', category=UI,
    ),
    "ui_language.admin_crowd_add_places": _D(
        'Button that prompts for a new total number of places on the Prolific study',
        type="string", default='Add places…', category=UI,
    ),
    "ui_language.admin_crowd_auto_scale": _D(
        "Button that sizes the Prolific study's places to the remaining annotation slots",
        type="string", default='Auto-scale places', category=UI,
    ),
    "ui_language.admin_crowd_approve_all": _D(
        'Button that approves every submission awaiting review; {n} is how many',
        type="string", default='Approve all awaiting ({n})', category=UI,
    ),
    "ui_language.admin_crowd_th_participant": _D(
        'Column header for the participant ID in the Prolific submissions table',
        type="string", default='Participant', category=UI,
    ),
    "ui_language.admin_crowd_th_started": _D(
        'Column header for the start time in the Prolific submissions table',
        type="string", default='Started', category=UI,
    ),
    "ui_language.admin_crowd_th_actions": _D(
        'Column header for the approve/reject buttons in the Prolific submissions table',
        type="string", default='Actions', category=UI,
    ),
    "ui_language.admin_crowd_no_submissions": _D(
        'Empty-state row of the Prolific submissions table',
        type="string", default='No submissions yet.', category=UI,
    ),
    "ui_language.admin_crowd_action_failed": _D(
        'Error toast when a Prolific study action fails; {action} is the API action name (publish, pause, start or stop)',
        type="string", default='Study {action} failed: {error}', category=UI,
    ),
    "ui_language.admin_crowd_places_prompt": _D(
        'Browser prompt asking for the new total number of Prolific study places',
        type="string", default='New total_available_places (can only increase):', category=UI,
    ),
    "ui_language.admin_crowd_places_failed": _D(
        'Error toast when increasing Prolific study places fails',
        type="string", default='Increasing places failed: {error}', category=UI,
    ),
    "ui_language.admin_crowd_auto_scaled": _D(
        "Alert after auto-scaling the Prolific study's places",
        type="string", default='Auto-scaled to {places} places ({slots} annotation slots remaining).', category=UI,
    ),
    "ui_language.admin_crowd_auto_scale_failed": _D(
        'Error toast when auto-scaling Prolific study places fails',
        type="string", default='Auto-scale failed: {error}', category=UI,
    ),
    "ui_language.admin_crowd_approve_failed": _D(
        'Error toast when approving a Prolific submission fails',
        type="string", default='Approve failed: {error}', category=UI,
    ),
    "ui_language.admin_crowd_reject_prompt": _D(
        'Browser prompt asking for the message sent with a Prolific rejection',
        type="string", default='Rejection message (Prolific requires at least 100 characters):', category=UI,
    ),
    "ui_language.admin_crowd_reject_failed": _D(
        'Error toast when rejecting a Prolific submission fails',
        type="string", default='Reject failed: {error}', category=UI,
    ),
    "ui_language.admin_crowd_bulk_approve_failed": _D(
        'Error toast when bulk-approving Prolific submissions fails',
        type="string", default='Bulk approve failed: {error}', category=UI,
    ),
    "ui_language.admin_crowd_workers": _D(
        'Label of the total worker count in the Crowdsourcing tab summary',
        type="string", default='Workers', category=UI,
    ),
    "ui_language.admin_crowd_workers_sub": _D(
        'Sub-line under the Crowdsourcing worker count, saying it covers all platforms',
        type="string", default='all platforms', category=UI,
    ),
    "ui_language.admin_crowd_n_studies": _D(
        'Sub-line under the Prolific worker count in the Crowdsourcing summary: number of studies',
        type="string", default='{n} study/studies', category=UI,
    ),
    "ui_language.admin_crowd_n_hits": _D(
        'Sub-line under the MTurk worker count in the Crowdsourcing summary: number of HITs',
        type="string", default='{n} HIT(s)', category=UI,
    ),
    "ui_language.admin_crowd_other": _D(
        'Label of the non-platform worker count in the Crowdsourcing summary, and heading of that platform card',
        type="string", default='Other', category=UI,
    ),
    "ui_language.admin_crowd_other_sub": _D(
        'Sub-line under the Other worker count in the Crowdsourcing summary',
        type="string", default='direct or non-platform', category=UI,
    ),
    "ui_language.admin_crowd_no_workers": _D(
        'Empty state of the Crowdsourcing tab when no platform workers have been seen',
        type="string", default='No crowdsourcing workers detected. Workers will appear here when they access the task via Prolific or MTurk.', category=UI,
    ),
    "ui_language.admin_crowd_n_workers": _D(
        'Worker count shown in the header of each Crowdsourcing platform card',
        type="string", default='{n} workers', category=UI,
    ),
    "ui_language.admin_crowd_avg_per_worker": _D(
        'Stat label for average annotations per worker on a Crowdsourcing platform card',
        type="string", default='Avg per Worker', category=UI,
    ),
    "ui_language.admin_stat_avg_time": _D(
        'Stat label for average time per worker on a Crowdsourcing platform card',
        type="string", default='Avg Time', category=UI,
    ),
    "ui_language.admin_stat_completed": _D(
        'Stat label for the count of workers who finished, on a Crowdsourcing platform card',
        type="string", default='Completed', category=UI,
    ),
    "ui_language.admin_stat_in_progress": _D(
        'Stat label for the count of workers still working, on a Crowdsourcing platform card',
        type="string", default='In Progress', category=UI,
    ),
    "ui_language.admin_crowd_study_ids": _D(
        'Bold label before the list of Prolific study IDs on the Prolific platform card',
        type="string", default='Study IDs:', category=UI,
    ),
    "ui_language.admin_crowd_hit_ids": _D(
        'Bold label before the list of MTurk HIT IDs on the MTurk platform card',
        type="string", default='HIT IDs:', category=UI,
    ),
    "ui_language.admin_tp_hist_aria": _D(
        'Accessible description of the time-per-item histogram on the Throughput tab',
        type="string", default='Histogram of active time per item for {who}: median {p50}s, 90% under {p90}s, {n} items', category=UI,
    ),
    "ui_language.admin_tp_hist_caption": _D(
        'Caption under the time-per-item histogram on the Throughput tab; durations are already formatted',
        type="string", default='Half the items took under {p50} of active time; the middle half between {p25} and {p75}; 90% under {p90} ({n} timed items).', category=UI,
    ),
    "ui_language.admin_codes_stat_undefined_title": _D(
        'Tooltip of an n/a cell in the agreement-by-code table on the Codes tab',
        type="string", default='Not defined: no pair compared, or neither coder ever applied the code', category=UI,
    ),
    "ui_language.admin_value_na": _D(
        'Placeholder (n/a) in admin tables and stats where a value cannot be computed',
        type="string", default='n/a', category=UI,
    ),
    "ui_language.admin_codes_agree_note_pair_one": _D(
        'Note above the agreement-by-code table when two coders are picked and one item was compared',
        type="string", default='{n} item saved by two or more of {a} and {b}.', category=UI,
    ),
    "ui_language.admin_codes_agree_note_pair_other": _D(
        'Note above the agreement-by-code table when two coders are picked and several items were compared',
        type="string", default='{n} items saved by two or more of {a} and {b}.', category=UI,
    ),
    "ui_language.admin_codes_agree_note_all_one": _D(
        'Note above the agreement-by-code table across all coders when one item was compared',
        type="string", default='{n} item saved by two or more of the coders.', category=UI,
    ),
    "ui_language.admin_codes_agree_note_all_other": _D(
        'Note above the agreement-by-code table across all coders when several items were compared',
        type="string", default='{n} items saved by two or more of the coders.', category=UI,
    ),
    "ui_language.admin_codes_agree_none": _D(
        'Note in the agreement-by-code section when no item has been saved by two coders',
        type="string", default='No item has been saved by two coders yet, so there is nothing to compare.', category=UI,
    ),
    "ui_language.admin_codes_unit_item": _D(
        'Unit column value in the agreement-by-code table for whole-item codes',
        type="string", default='item', category=UI,
    ),
    "ui_language.admin_codes_unit_character": _D(
        'Unit column value in the agreement-by-code table for span codes',
        type="string", default='character', category=UI,
    ),
    "ui_language.admin_codes_th_code": _D(
        'Column header for the code name in the agreement-by-code table',
        type="string", default='Code', category=UI,
    ),
    "ui_language.admin_codes_th_unit": _D(
        'Column header for the unit (item or character) in the agreement-by-code table',
        type="string", default='Unit', category=UI,
    ),
    "ui_language.admin_codes_th_agreement": _D(
        'Column header for percent agreement in the agreement-by-code table',
        type="string", default='Agreement', category=UI,
    ),
    "ui_language.admin_codes_th_overlap": _D(
        'Column header for the overlap share in the agreement-by-code table',
        type="string", default='Overlap', category=UI,
    ),
    "ui_language.admin_codes_th_items_coded": _D(
        'Column header for the count of items carrying the code in the agreement-by-code table',
        type="string", default='Items coded', category=UI,
    ),
    "ui_language.admin_codes_agree_no_codes": _D(
        'Empty state of the agreement-by-code table when no code was applied on the shared items',
        type="string", default='No code applied on the shared items yet.', category=UI,
    ),
    "ui_language.admin_codes_agree_failed": _D(
        'Error in the agreement-by-code section when it fails to load',
        type="string", default='Could not load agreement: {error}', category=UI,
    ),
    "ui_language.admin_codes_pick_two_different": _D(
        'Note in the compare-two-coders section when the same coder is picked twice',
        type="string", default='Pick two different coders.', category=UI,
    ),
    "ui_language.admin_codes_compare_note_one": _D(
        'Note above the two-coder comparison table when the coders share one item',
        type="string", default='{n} item saved by both. Characters coded by one coder only, most first.', category=UI,
    ),
    "ui_language.admin_codes_compare_note_other": _D(
        'Note above the two-coder comparison table when the coders share several items',
        type="string", default='{n} items saved by both. Characters coded by one coder only, most first.', category=UI,
    ),
    "ui_language.admin_codes_compare_none": _D(
        'Note in the compare-two-coders section when the two coders share no item',
        type="string", default='{a} and {b} have not both saved any item.', category=UI,
    ),
    "ui_language.admin_codes_only": _D(
        'Column header and legend entry for what only one coder coded; {name} is the coder',
        type="string", default='{name} only', category=UI,
    ),
    "ui_language.admin_codes_compare_caption": _D(
        'Screen-reader caption of the two-coder comparison table',
        type="string", default='Items both coders saved', category=UI,
    ),
    "ui_language.admin_codes_th_item": _D(
        'Column header for the item ID in the two-coder comparison table',
        type="string", default='Item', category=UI,
    ),
    "ui_language.admin_codes_th_both": _D(
        'Column header for what both coders coded in the two-coder comparison table',
        type="string", default='Both', category=UI,
    ),
    "ui_language.admin_codes_th_differ": _D(
        'Column header for the codes the two coders applied differently',
        type="string", default='Codes that differ', category=UI,
    ),
    "ui_language.admin_codes_none": _D(
        'Value of the Codes that differ column when the two coders agree on every code',
        type="string", default='none', category=UI,
    ),
    "ui_language.admin_codes_compare_failed": _D(
        'Note in the compare-two-coders section when the comparison fails to load',
        type="string", default='Could not compare: {error}', category=UI,
    ),
    "ui_language.admin_codes_item_title": _D(
        'Heading of the one-item comparison detail on the Codes tab; {id} is the item ID',
        type="string", default='Item {id}', category=UI,
    ),
    "ui_language.admin_codes_legend_both": _D(
        'Legend entry for text both coders coded in the one-item comparison detail',
        type="string", default='both', category=UI,
    ),
    "ui_language.admin_codes_compare_counts": _D(
        'Per-code character counts in the one-item comparison detail: coded by both, by the first coder only, by the second only',
        type="string", default='{both} both, {n_a} {a} only, {n_b} {b} only', category=UI,
    ),
    "ui_language.admin_codes_whole_item_caption": _D(
        'Screen-reader caption of the whole-item code table in the one-item comparison detail',
        type="string", default='Whole-item codes', category=UI,
    ),
    "ui_language.admin_codes_th_whole_item": _D(
        'Column header for whole-item codes in the one-item comparison detail',
        type="string", default='Whole-item code', category=UI,
    ),
    "ui_language.admin_codes_applied": _D(
        'Cell value in the whole-item code table when the coder applied the code',
        type="string", default='applied', category=UI,
    ),
    "ui_language.admin_codes_not_applied": _D(
        'Cell value in the whole-item code table when the coder did not apply the code',
        type="string", default='no', category=UI,
    ),
    "ui_language.admin_codes_neither_coded": _D(
        'Note in the one-item comparison detail when neither coder coded the item',
        type="string", default='Neither coder coded this item.', category=UI,
    ),
    "ui_language.admin_codes_item_failed": _D(
        'Error in the one-item comparison detail when it fails to load',
        type="string", default='Could not load the item: {error}', category=UI,
    ),
    "ui_language.admin_codes_no_overlaps": _D(
        'Empty state of the co-occurrence matrix in overlapping-spans mode',
        type="string", default='No overlapping spans yet.', category=UI,
    ),
    "ui_language.admin_codes_no_codes": _D(
        'Empty state of the co-occurrence matrix in same-item mode',
        type="string", default='No codes applied yet.', category=UI,
    ),
    "ui_language.admin_codes_cooc_n_one": _D(
        'First sentence of the note above the co-occurrence matrix when one item has codes',
        type="string", default='{n} item with codes.', category=UI,
    ),
    "ui_language.admin_codes_cooc_n_other": _D(
        'First sentence of the note above the co-occurrence matrix when several items have codes',
        type="string", default='{n} items with codes.', category=UI,
    ),
    "ui_language.admin_codes_cooc_pct_note": _D(
        'Sentence added to the co-occurrence note in percentage mode, defining a cell',
        type="string", default="A cell is the share of the row code's items that also carry the column code.", category=UI,
    ),
    "ui_language.admin_codes_cooc_truncated": _D(
        'Sentence added to the co-occurrence note when the matrix shows only the most frequent codes',
        type="string", default='Showing the {max} most frequent of {total} codes.', category=UI,
    ),
    "ui_language.admin_codes_cooc_diagonal": _D(
        'Last sentence of the co-occurrence note, explaining the diagonal',
        type="string", default="The diagonal is each code's own item count.", category=UI,
    ),
    "ui_language.admin_codes_cell_title_one": _D(
        'Tooltip of a co-occurrence matrix cell counting one item',
        type="string", default='{row} and {col}: {n} item, {pct}% of {row}', category=UI,
    ),
    "ui_language.admin_codes_cell_title_other": _D(
        'Tooltip of a co-occurrence matrix cell counting several items',
        type="string", default='{row} and {col}: {n} items, {pct}% of {row}', category=UI,
    ),
    "ui_language.admin_codes_cooc_caption": _D(
        'Screen-reader caption of the co-occurrence matrix',
        type="string", default='Code co-occurrence', category=UI,
    ),
    "ui_language.admin_codes_cooc_failed": _D(
        'Error in the co-occurrence section when it fails to load',
        type="string", default='Could not load co-occurrence: {error}', category=UI,
    ),
    "ui_language.admin_codes_xtab_no_values": _D(
        'Note in the crosstab section when no item or case has the chosen attribute',
        type="string", default='No item or case has a value for "{attr}".', category=UI,
    ),
    "ui_language.admin_codes_xtab_n_one": _D(
        'Note above the crosstab when one item has the chosen attribute',
        type="string", default='{n} item has a value for "{attr}".', category=UI,
    ),
    "ui_language.admin_codes_xtab_n_other": _D(
        'Note above the crosstab when several items have the chosen attribute',
        type="string", default='{n} items have a value for "{attr}".', category=UI,
    ),
    "ui_language.admin_codes_xtab_pct_note": _D(
        'Sentence added to the crosstab note in percentage mode, defining a cell',
        type="string", default="A cell is the share of that column's items that carry the code.", category=UI,
    ),
    "ui_language.admin_n_items": _D(
        "Item count under each crosstab column header, and the summary of a flagged annotator's item list on the Reference monitor tab",
        type="string", default='{n} items', category=UI,
    ),
    "ui_language.admin_codes_xtab_caption": _D(
        'Screen-reader caption of the crosstab; {attr} is the attribute name',
        type="string", default='Codes by {attr}', category=UI,
    ),
    "ui_language.admin_codes_th_all": _D(
        "Header of the crosstab's total column",
        type="string", default='All', category=UI,
    ),
    "ui_language.admin_codes_xtab_no_codes": _D(
        'Empty state of the crosstab when the matching items carry no codes',
        type="string", default='No codes on those items yet.', category=UI,
    ),
    "ui_language.admin_codes_xtab_failed": _D(
        'Error in the crosstab section when it fails to load',
        type="string", default='Could not load the crosstab: {error}', category=UI,
    ),
    "ui_language.admin_tp_items_per_hour": _D(
        'Label of the items-per-active-hour figure in the Throughput summary, and caption of the pace-by-day chart',
        type="string", default='Items per active hour', category=UI,
    ),
    "ui_language.admin_tp_n_timed_items": _D(
        'Sub-line under the Throughput items-per-hour figure: how many items were timed',
        type="string", default='{n} timed items', category=UI,
    ),
    "ui_language.admin_tp_median_time": _D(
        'Label of the median-time figure in the Throughput summary, and its column header in the By annotator table',
        type="string", default='Median time per item', category=UI,
    ),
    "ui_language.admin_tp_active_time_sub": _D(
        'Sub-line under the Throughput median-time figure, saying it is active time',
        type="string", default='active time', category=UI,
    ),
    "ui_language.admin_tp_active_time": _D(
        'Label of the active-time figure in the Throughput summary, and its column header in the By annotator and By day tables',
        type="string", default='Active time', category=UI,
    ),
    "ui_language.admin_tp_n_annotators": _D(
        'Sub-line under the Throughput active-time figure: number of annotators',
        type="string", default='{n} annotators', category=UI,
    ),
    "ui_language.admin_tp_check_items": _D(
        'Label of the attention/gold check item count in the Throughput summary',
        type="string", default='Check items', category=UI,
    ),
    "ui_language.admin_tp_check_items_sub": _D(
        'Sub-line under the Throughput check item count, saying they are excluded from the other figures',
        type="string", default='attention and gold, not counted above', category=UI,
    ),
    "ui_language.admin_tp_th_items_per_hour": _D(
        'Column header for items per active hour in the Throughput By annotator and By day tables',
        type="string", default='Items / active hour', category=UI,
    ),
    "ui_language.admin_tp_th_pace": _D(
        'Column header for the per-day pace sparkline in the Throughput By annotator table',
        type="string", default='Pace by day', category=UI,
    ),
    "ui_language.admin_tp_time_per_item": _D(
        "Heading of the Throughput time-per-item card, and the column header of each annotator's time spread",
        type="string", default='Time per item', category=UI,
    ),
    "ui_language.admin_tp_th_reviewed": _D(
        'Column header for reviewed items in the Throughput By annotator table, shown when the review workflow is on',
        type="string", default='Reviewed', category=UI,
    ),
    "ui_language.admin_tp_th_first_pass": _D(
        'Column header for first-pass approval in the Throughput By annotator table, shown when the review workflow is on',
        type="string", default='First-pass approval', category=UI,
    ),
    "ui_language.admin_tp_th_rework": _D(
        'Column header for the rework rate in the Throughput By annotator table, shown when the review workflow is on',
        type="string", default='Rework', category=UI,
    ),
    "ui_language.admin_tp_pace_aria": _D(
        "Accessible description of an annotator's pace sparkline in the Throughput table; {values} lists day and rate",
        type="string", default='Items per active hour by day for {who}: {values}', category=UI,
    ),
    "ui_language.admin_tp_spread_aria": _D(
        "Accessible description of an annotator's time-per-item mini histogram in the Throughput table",
        type="string", default='Time per item for {who}: median {p50}s, 10% under {p10}s, 90% under {p90}s', category=UI,
    ),
    "ui_language.admin_tp_one_day": _D(
        'Placeholder in the Throughput pace column when an annotator worked on only one day',
        type="string", default='one day', category=UI,
    ),
    "ui_language.admin_tp_items_per_day": _D(
        'Caption of the items-saved-per-day chart on the Throughput tab',
        type="string", default='Items saved per day', category=UI,
    ),
    "ui_language.admin_tp_items_per_day_aria": _D(
        'Accessible description of the items-saved-per-day chart; {values} lists day and count',
        type="string", default='Items saved per day: {values}', category=UI,
    ),
    "ui_language.admin_tp_items_per_hour_aria": _D(
        'Accessible description of the items-per-active-hour-by-day chart; {values} lists day and rate',
        type="string", default='Items per active hour by day: {values}', category=UI,
    ),
    "ui_language.admin_tp_too_few_days": _D(
        'Placeholder for the items-per-active-hour chart when fewer than two days have timed items',
        type="string", default='Fewer than two days with timed items.', category=UI,
    ),
    "ui_language.admin_tp_trend_pending": _D(
        'Placeholder for the Throughput trend charts before work has been saved on two days',
        type="string", default='The trend charts appear once work has been saved on two or more days.', category=UI,
    ),
    "ui_language.admin_tp_all_annotators": _D(
        'Who the Throughput time-per-item histogram covers, inserted into its accessible description',
        type="string", default='all annotators', category=UI,
    ),
    "ui_language.admin_tp_no_timed_items": _D(
        'Empty state of the Throughput time-per-item card',
        type="string", default='No timed items yet.', category=UI,
    ),
    "ui_language.admin_tp_by_annotator": _D(
        'Heading of the Throughput By annotator card',
        type="string", default='By annotator', category=UI,
    ),
    "ui_language.admin_tp_by_day": _D(
        'Heading of the Throughput By day card',
        type="string", default='By day (UTC)', category=UI,
    ),
    "ui_language.admin_tp_th_day": _D(
        'Column header for the date in the Throughput By day table',
        type="string", default='Day', category=UI,
    ),
    "ui_language.admin_tp_no_items": _D(
        'Empty state of the Throughput tab when no annotator has saved an item',
        type="string", default='No annotator has saved an item yet.', category=UI,
    ),
    "ui_language.admin_tp_failed": _D(
        'Error on the Throughput tab when it fails to load',
        type="string", default='Could not load throughput: {error}', category=UI,
    ),
    "ui_language.admin_ai_no_schemes": _D(
        'Empty state of the AI influence tab when no scheme can be compared',
        type="string", default='No radio, multiselect, likert or select scheme to compare.', category=UI,
    ),
    "ui_language.admin_ai_matched_more_ci": _D(
        'Summary under an AI influence table when assisted answers matched the model more often, with a 95% interval',
        type="string", default='Assisted answers matched the model {d} points more often than held-out ones (95% interval {lo} to {hi} points).', category=UI,
    ),
    "ui_language.admin_ai_matched_less_ci": _D(
        'Summary under an AI influence table when assisted answers matched the model less often, with a 95% interval',
        type="string", default='Assisted answers matched the model {d} points less often than held-out ones (95% interval {lo} to {hi} points).', category=UI,
    ),
    "ui_language.admin_ai_matched_more": _D(
        'Summary under an AI influence table when assisted answers matched the model more often, without an interval',
        type="string", default='Assisted answers matched the model {d} points more often than held-out ones.', category=UI,
    ),
    "ui_language.admin_ai_matched_less": _D(
        'Summary under an AI influence table when assisted answers matched the model less often, without an interval',
        type="string", default='Assisted answers matched the model {d} points less often than held-out ones.', category=UI,
    ),
    "ui_language.admin_ai_th_group": _D(
        'Column header for the assisted/held-out group in the AI influence table',
        type="string", default='Group', category=UI,
    ),
    "ui_language.admin_ai_th_answers": _D(
        'Column header for the answer count in the AI influence and Assistance arms tables',
        type="string", default='Answers', category=UI,
    ),
    "ui_language.admin_ai_th_match_model": _D(
        'Column header for the share of answers matching the model, in the AI influence and Assistance arms tables',
        type="string", default='Match the model', category=UI,
    ),
    "ui_language.admin_ai_th_match_gold": _D(
        'Column header for gold accuracy in the AI influence table',
        type="string", default='Match gold', category=UI,
    ),
    "ui_language.admin_ai_th_alpha": _D(
        "Column header for Krippendorff's alpha within each group in the AI influence table",
        type="string", default='Alpha within group', category=UI,
    ),
    "ui_language.admin_ai_assisted": _D(
        'Row label for answers given with AI assistance in the AI influence table',
        type="string", default='Assisted', category=UI,
    ),
    "ui_language.admin_ai_held_out": _D(
        'Row label for held-out answers given without AI assistance in the AI influence table',
        type="string", default='Held out', category=UI,
    ),
    "ui_language.admin_ai_failed": _D(
        'Error on the AI influence and Assistance arms tabs when they fail to load',
        type="string", default='Could not load the comparison: {error}', category=UI,
    ),
    "ui_language.admin_arms_no_schemes": _D(
        'Empty state of the Assistance arms tab when no scheme can be compared',
        type="string", default='No radio, select, likert, slider or triage scheme to compare.', category=UI,
    ),
    "ui_language.admin_arms_pts": _D(
        "Difference in percentage points in the Assistance arms table's Model match vs none column",
        type="string", default='{d} pts', category=UI,
    ),
    "ui_language.admin_range_to": _D(
        'An interval from {lo} to {hi}, in the Assistance arms and Reference monitor tables',
        type="string", default='{lo} to {hi}', category=UI,
    ),
    "ui_language.admin_arms_second_look": _D(
        'Second-look counts in the Assistance arms table; {precision} is the formatted flip precision',
        type="string", default='{prompts} prompts, {placebo} placebo, {changes} changed; flip precision {precision}', category=UI,
    ),
    "ui_language.admin_arms_th_arm": _D(
        'Column header for the experiment arm in the Assistance arms table',
        type="string", default='Arm', category=UI,
    ),
    "ui_language.admin_arms_th_when_right": _D(
        'Column header for model agreement on items where the model was right, in the Assistance arms table',
        type="string", default='…when the model was right', category=UI,
    ),
    "ui_language.admin_arms_th_when_wrong": _D(
        'Column header for model agreement on items where the model was wrong, in the Assistance arms table',
        type="string", default='…when it was wrong', category=UI,
    ),
    "ui_language.admin_arms_th_match_majority": _D(
        'Column header for agreement with the unassisted majority in the Assistance arms table',
        type="string", default='Match unassisted majority', category=UI,
    ),
    "ui_language.admin_th_median_time": _D(
        'Column header for median time in the Assistance arms and Reference monitor tables',
        type="string", default='Median time', category=UI,
    ),
    "ui_language.admin_arms_th_vs_none": _D(
        'Column header for the difference in model agreement against the no-assistance arm',
        type="string", default='Model match vs none', category=UI,
    ),
    "ui_language.admin_arms_th_second_look": _D(
        'Column header for the second-look prompt counts in the Assistance arms table',
        type="string", default='Second look', category=UI,
    ),
    "ui_language.admin_arms_reference_note": _D(
        'Note under each Assistance arms table: items with an unassisted majority and items with a model answer',
        type="string", default='{n_ref} items have an unassisted majority to judge the model by; {n_model} have a model answer.', category=UI,
    ),
    "ui_language.admin_ref_off": _D(
        'Message on the Reference monitor tab when the server reports it off without a reason',
        type="string", default='Off.', category=UI,
    ),
    "ui_language.admin_ref_no_schemes": _D(
        'Empty state of the Reference monitor tab when no scheme can be answered by the reference model',
        type="string", default='No scheme the reference model can answer.', category=UI,
    ),
    "ui_language.admin_ref_team_median": _D(
        "Line above each Reference monitor table giving the team's median confident-disagreement rate",
        type="string", default='Team median: {pct}', category=UI,
    ),
    "ui_language.admin_ref_th_counted": _D(
        'Column header for the count of answers counted in the Reference monitor table',
        type="string", default='Answers counted', category=UI,
    ),
    "ui_language.admin_ref_th_confident": _D(
        'Column header for the confident-disagreement rate in the Reference monitor table',
        type="string", default='Confident disagreement', category=UI,
    ),
    "ui_language.admin_ref_th_interval": _D(
        "Column header for the rate's interval in the Reference monitor table",
        type="string", default='Interval', category=UI,
    ),
    "ui_language.admin_ref_th_by_label": _D(
        'Column header for the per-label breakdown in the Reference monitor table',
        type="string", default='By label', category=UI,
    ),
    "ui_language.admin_ref_th_flag": _D(
        'Column header for flags in the Reference monitor table',
        type="string", default='Flag', category=UI,
    ),
    "ui_language.admin_ref_no_answers": _D(
        'Empty-state row of a Reference monitor table',
        type="string", default='No counted answers yet.', category=UI,
    ),
    "ui_language.admin_ref_failed": _D(
        'Error on the Reference monitor tab when it fails to load',
        type="string", default='Could not load the reference monitor: {error}', category=UI,
    ),
    "ui_language.admin_wp_failed": _D(
        'Error in the Writing Process panel when typing sessions cannot be read',
        type="string", default='Could not read typing sessions: {error}', category=UI,
    ),
    "ui_language.admin_wp_no_sessions": _D(
        'Empty state of the Writing Process panel when the server gives no reason',
        type="string", default='No typing sessions recorded yet.', category=UI,
    ),
    "ui_language.admin_read_this_first": _D(
        'Bold lead-in of the caveat box at the top of the Writing Process and Authenticity panels',
        type="string", default='Read this first.', category=UI,
    ),
    "ui_language.admin_wp_typing_sessions": _D(
        'Stat label for the number of typing sessions in the Writing Process panel',
        type="string", default='Typing Sessions', category=UI,
    ),
    "ui_language.admin_stat_with_flag": _D(
        'Stat label for annotators with at least one flag in the Writing Process and Authenticity panels',
        type="string", default='With Any Flag', category=UI,
    ),
    "ui_language.admin_wp_fidelity": _D(
        'Stat label for capture fidelity in the Writing Process panel',
        type="string", default='Fidelity', category=UI,
    ),
    "ui_language.admin_yes": _D(
        'Yes value of the Calibrated stat in the Writing Process panel',
        type="string", default='Yes', category=UI,
    ),
    "ui_language.admin_no": _D(
        'No value of the Calibrated stat in the Writing Process panel',
        type="string", default='No', category=UI,
    ),
    "ui_language.admin_wp_calibrated": _D(
        'Stat label saying whether typing detection is calibrated, in the Writing Process panel',
        type="string", default='Calibrated', category=UI,
    ),
    "ui_language.admin_wp_th_sessions": _D(
        'Column header for typing sessions in the Writing Process table',
        type="string", default='Sessions', category=UI,
    ),
    "ui_language.admin_wp_th_chars": _D(
        'Column header for characters typed in the Writing Process table',
        type="string", default='Chars', category=UI,
    ),
    "ui_language.admin_wp_th_median_iki": _D(
        'Column header for median inter-key interval in the Writing Process table',
        type="string", default='Median IKI', category=UI,
    ),
    "ui_language.admin_wp_th_rhythm_cv": _D(
        'Column header for typing rhythm variability in the Writing Process table',
        type="string", default='Rhythm CV', category=UI,
    ),
    "ui_language.admin_wp_th_pauses": _D(
        'Column header for pauses of two seconds or more per 100 characters in the Writing Process table',
        type="string", default='Pauses ≥2s /100ch', category=UI,
    ),
    "ui_language.admin_wp_th_pasted": _D(
        'Column header for the pasted share of text in the Writing Process table',
        type="string", default='Pasted', category=UI,
    ),
    "ui_language.admin_wp_th_silent_insert": _D(
        'Column header for the silent-insert ratio in the Writing Process table',
        type="string", default='Silent Insert', category=UI,
    ),
    "ui_language.admin_th_flags": _D(
        'Column header for flags in the Writing Process and Authenticity tables',
        type="string", default='Flags', category=UI,
    ),
    "ui_language.admin_th_risk": _D(
        'Column header for the risk score in the Writing Process and Authenticity tables',
        type="string", default='Risk', category=UI,
    ),
    "ui_language.admin_wp_mobile_title": _D(
        'Tooltip of the (mobile) marker beside an annotator in the Writing Process table',
        type="string", default='Some sessions used a mobile keyboard, where keystroke-count rules do not apply', category=UI,
    ),
    "ui_language.admin_wp_mobile": _D(
        'Marker beside an annotator in the Writing Process table when some sessions used a mobile keyboard',
        type="string", default='(mobile)', category=UI,
    ),
    "ui_language.admin_instance_n": _D(
        'Label of a flagged instance in the Writing Process and Authenticity evidence rows; {id} is the instance ID',
        type="string", default='instance {id}', category=UI,
    ),
    "ui_language.admin_au_no_data": _D(
        'Empty state of the Authenticity panel',
        type="string", default='No authenticity data recorded yet.', category=UI,
    ),
    "ui_language.admin_au_th_no_paradata": _D(
        'Column header for items without paradata in the Authenticity table',
        type="string", default='No Paradata', category=UI,
    ),
    "ui_language.admin_au_th_left_page": _D(
        'Column header for times the annotator left the page in the Authenticity table',
        type="string", default='Left Page', category=UI,
    ),
    "ui_language.admin_au_th_time_away": _D(
        'Column header for the share of time away from the page in the Authenticity table',
        type="string", default='Time Away', category=UI,
    ),
    "ui_language.admin_au_th_item_copies": _D(
        'Column header for copies of the item text in the Authenticity table',
        type="string", default='Item Copies', category=UI,
    ),
    "ui_language.admin_au_th_ext_pastes": _D(
        'Column header for pastes from outside the page in the Authenticity table',
        type="string", default='Ext. Pastes', category=UI,
    ),
    "ui_language.admin_au_th_automation": _D(
        'Column header for automation signals in the Authenticity table',
        type="string", default='Automation', category=UI,
    ),
    "ui_language.admin_au_n_synthetic": _D(
        'Automation cell in the Authenticity table: number of synthetic (untrusted) events',
        type="string", default='{n} synthetic', category=UI,
    ),
    "ui_language.admin_au_phase_page": _D(
        'Where a flagged Authenticity record came from when it was a survey or training page rather than an instance',
        type="string", default='survey / training page', category=UI,
    ),
    "ui_language.admin_beh_users": _D(
        'Label of the user count in the Behavioral tab summary',
        type="string", default='Users with data', category=UI,
    ),
    "ui_language.admin_beh_users_sub": _D(
        'Sub-line under the Behavioral user count',
        type="string", default='with behavioral tracking', category=UI,
    ),
    "ui_language.admin_stat_instances": _D(
        'Label of the instance count in the Behavioral tab summary',
        type="string", default='Instances', category=UI,
    ),
    "ui_language.admin_beh_instances_sub": _D(
        'Sub-line under the Behavioral instance count',
        type="string", default='tracked annotation sessions', category=UI,
    ),
    "ui_language.admin_beh_avg_time": _D(
        'Label of the average time per instance in the Behavioral tab summary',
        type="string", default='Avg time', category=UI,
    ),
    "ui_language.admin_beh_avg_time_sub": _D(
        'Sub-line under the Behavioral average time',
        type="string", default='per instance', category=UI,
    ),
    "ui_language.admin_stat_interactions": _D(
        'Label of the interaction count in the Behavioral tab summary',
        type="string", default='Interactions', category=UI,
    ),
    "ui_language.admin_beh_interactions_partial": _D(
        'Sub-line under the Behavioral interaction count when only some instances have an interaction log',
        type="string", default='clicks, focus, navigation · over {logged} of {total} instances', category=UI,
    ),
    "ui_language.admin_beh_interactions_sub": _D(
        'Sub-line under the Behavioral interaction count, listing what counts as an interaction',
        type="string", default='clicks, focus, navigation', category=UI,
    ),
    "ui_language.admin_beh_not_recorded": _D(
        'Value of the Behavioral interaction figure when no interaction log exists',
        type="string", default='Not recorded', category=UI,
    ),
    "ui_language.admin_beh_not_recorded_sub": _D(
        'Sub-line explaining why interactions were not recorded, in the Behavioral summary',
        type="string", default='these annotations were imported or seeded without an interaction log', category=UI,
    ),
    "ui_language.admin_beh_changes": _D(
        'Label of the annotation change count in the Behavioral tab summary',
        type="string", default='Annotation changes', category=UI,
    ),
    "ui_language.admin_beh_changes_sub": _D(
        'Sub-line under the Behavioral annotation change count',
        type="string", default='label modifications', category=UI,
    ),
    "ui_language.admin_beh_ai_requests": _D(
        'Label of the AI request count in the Behavioral tab summary',
        type="string", default='AI requests', category=UI,
    ),
    "ui_language.admin_beh_ai_requests_sub": _D(
        'Sub-line under the Behavioral AI request count',
        type="string", default='AI assistance requests', category=UI,
    ),
    "ui_language.admin_beh_total_requests": _D(
        'Stat label for total AI requests in the Behavioral AI Assistance Usage card',
        type="string", default='Total Requests', category=UI,
    ),
    "ui_language.admin_beh_accepted": _D(
        'Stat label for accepted AI suggestions in the Behavioral AI Assistance Usage card',
        type="string", default='Accepted', category=UI,
    ),
    "ui_language.admin_beh_rejected": _D(
        'Stat label for rejected AI suggestions in the Behavioral AI Assistance Usage card',
        type="string", default='Rejected', category=UI,
    ),
    "ui_language.admin_beh_accept_rate": _D(
        'Stat label for the AI acceptance rate in the Behavioral AI Assistance Usage card',
        type="string", default='Accept Rate', category=UI,
    ),
    "ui_language.admin_beh_avg_decision_time": _D(
        'Stat label for the average time to accept or reject an AI suggestion',
        type="string", default='Avg Decision Time', category=UI,
    ),
    "ui_language.admin_beh_no_ai": _D(
        'Empty state of the Behavioral AI Assistance Usage card',
        type="string", default='No AI assistance usage recorded yet.', category=UI,
    ),
    "ui_language.admin_beh_high_suspicion": _D(
        'Stat label for the count of high-suspicion users in the Behavioral Quality Indicators card',
        type="string", default='High Suspicion Users', category=UI,
    ),
    "ui_language.admin_beh_fast_items": _D(
        'Stat label for the share of annotators with items done in under five seconds, in the Quality Indicators card',
        type="string", default='Annotators with fast items (<5s)', category=UI,
    ),
    "ui_language.admin_beh_low_interaction": _D(
        'Stat label for the low-interaction rate in the Behavioral Quality Indicators card',
        type="string", default='Low Interaction Rate', category=UI,
    ),
    "ui_language.admin_beh_no_change": _D(
        'Stat label for the no-change rate in the Behavioral Quality Indicators card',
        type="string", default='No Change Rate', category=UI,
    ),
    "ui_language.admin_beh_interaction_types": _D(
        'Heading of the interaction type list in the Behavioral Quality Indicators card',
        type="string", default='Interaction Types', category=UI,
    ),
    "ui_language.admin_beh_change_sources": _D(
        'Heading of the change source list in the Behavioral Quality Indicators card',
        type="string", default='Change Sources', category=UI,
    ),
    "ui_language.admin_beh_no_log_title": _D(
        'Tooltip of a not recorded cell in the Behavioral per-user table',
        type="string", default='No interaction log for this annotator: imported or seeded annotations', category=UI,
    ),
    "ui_language.admin_beh_not_recorded_cell": _D(
        'Interactions cell in the Behavioral per-user table when the annotator has no interaction log',
        type="string", default='not recorded', category=UI,
    ),
    "ui_language.admin_err_config_load": _D(
        'Error toast when the admin Configuration tab fails to load the current settings',
        type="string", default='Failed to load configuration', category=UI,
    ),
    "ui_language.admin_strat_needs_restart": _D(
        'Tooltip of an assignment strategy option that cannot be switched live in the Configuration form',
        type="string", default='Needs a restart: set assignment_strategy in the config file', category=UI,
    ),
    "ui_language.admin_cfg_limit_invalid": _D(
        'Error toast when a cap in the Configuration form is not a number of 1 or more; {no_limit} is the checkbox label',
        type="string", default='{label}: enter a number of 1 or more, or tick "{no_limit}".', category=UI,
    ),
    "ui_language.admin_ok_config_unchanged": _D(
        'Toast when the Configuration form is saved with no setting changed',
        type="string", default='Nothing to save: no setting was changed', category=UI,
    ),
    "ui_language.admin_err_bws_load": _D(
        'Error toast when the BWS Scoring tab fails to load',
        type="string", default='Failed to load BWS scoring data', category=UI,
    ),
    "ui_language.admin_err_bws_generation": _D(
        'Error toast when the server reports BWS score generation failed without a reason',
        type="string", default='BWS score generation failed', category=UI,
    ),
    "ui_language.admin_err_bws_generate": _D(
        'Error toast when the request to generate BWS scores fails',
        type="string", default='Failed to generate BWS scores', category=UI,
    ),
    "ui_language.admin_bws_unavailable": _D(
        'Message on the BWS Scoring tab when scoring is not available',
        type="string", default='BWS scoring not available.', category=UI,
    ),
    "ui_language.admin_bws_pool_items": _D(
        'Card label for the number of pool items on the BWS Scoring tab',
        type="string", default='Pool Items', category=UI,
    ),
    "ui_language.admin_bws_annotations": _D(
        'Card label for the number of BWS annotations on the BWS Scoring tab',
        type="string", default='BWS Annotations', category=UI,
    ),
    "ui_language.admin_bws_scoring_method": _D(
        'Card label for the scoring method on the BWS Scoring tab',
        type="string", default='Scoring Method', category=UI,
    ),
    "ui_language.admin_mace_running": _D(
        'Label of the Run MACE button while MACE runs',
        type="string", default='Running...', category=UI,
    ),
    "ui_language.admin_err_mace_trigger_failed": _D(
        'Error toast when the server reports the MACE run failed without a reason',
        type="string", default='MACE trigger failed', category=UI,
    ),
    "ui_language.admin_mace_not_enabled": _D(
        'Message on the MACE tab when MACE is not enabled',
        type="string", default='MACE is not enabled in the configuration.', category=UI,
    ),
    "ui_language.admin_mace_results_available": _D(
        'MACE status card value once results exist',
        type="string", default='Results Available', category=UI,
    ),
    "ui_language.admin_mace_not_run": _D(
        'MACE status card value before MACE has run',
        type="string", default='Not Run Yet', category=UI,
    ),
    "ui_language.admin_mace_status_desc": _D(
        'Description under the MACE status card',
        type="string", default='MACE estimation status', category=UI,
    ),
    "ui_language.admin_mace_schemas": _D(
        'Heading of the MACE schemas card',
        type="string", default='Schemas', category=UI,
    ),
    "ui_language.admin_mace_schemas_desc": _D(
        'Description under the MACE schemas card',
        type="string", default='Schemas processed', category=UI,
    ),
    "ui_language.admin_mace_annotators_desc": _D(
        'Description under the MACE annotators card',
        type="string", default='With competence scores', category=UI,
    ),
    "ui_language.admin_mace_trigger_desc": _D(
        'Description under the MACE configuration card, which shows how often MACE runs',
        type="string", default='Trigger every N annotations', category=UI,
    ),
    "ui_language.admin_mace_level_high": _D(
        'Reliability label for a MACE competence of 0.7 or more',
        type="string", default='High', category=UI,
    ),
    "ui_language.admin_mace_level_low": _D(
        'Reliability label for a MACE competence under 0.5',
        type="string", default='Low', category=UI,
    ),
    "ui_language.admin_mace_level_moderate": _D(
        'Reliability label for a MACE competence from 0.5 to under 0.7',
        type="string", default='Moderate', category=UI,
    ),
    "ui_language.admin_mace_no_predictions": _D(
        'Empty state of the MACE predicted labels section',
        type="string", default='No predictions available.', category=UI,
    ),
    "ui_language.admin_action_failed": _D(
        "Error toast when a toast's action (such as Undo) fails; {action} is the action's label",
        type="string", default='{action} failed: {error}', category=UI,
    ),
    "ui_language.admin_dismiss": _D(
        'Accessible name of the close button on admin dashboard toasts',
        type="string", default='Dismiss', category=UI,
    ),
    "ui_language.admin_emb_error_label": _D(
        'Bold lead-in of the error shown when the Embeddings visualization fails to load',
        type="string", default='Error:', category=UI,
    ),
    "ui_language.admin_emb_failed": _D(
        'Error shown when the Embeddings visualization fails to load without a reason',
        type="string", default='Failed to load visualization', category=UI,
    ),
    "ui_language.publish_page_title": _D(
        'Browser tab title of the admin Publish Dataset page',
        type="string", default='Publish Dataset', category=UI,
    ),
    "ui_language.publish_heading": _D(
        'Main heading at the top of the admin Publish Dataset page',
        type="string", default='Publish Dataset', category=UI,
    ),
    "ui_language.publish_back_to_admin": _D(
        'Link in the Publish Dataset page header that returns to the admin dashboard (shown after a left arrow)',
        type="string", default='Back to admin', category=UI,
    ),
    "ui_language.publish_lede": _D(
        'Introductory paragraph under the Publish Dataset heading explaining what publishing does',
        type="string", default="Package this project's annotations into a well-documented, reusable dataset and publish it to the HuggingFace Hub, deposit it on Zenodo for a citable DOI, or download a self-contained archive. A rich README (dataset card) with label distributions and inter-annotator agreement is generated automatically — the same numbers you get from Paper Mode.", category=UI,
    ),
    "ui_language.publish_step_target": _D(
        'Heading of the first card on the Publish Dataset page, where the publishing target is chosen',
        type="string", default='1 · Target', category=UI,
    ),
    "ui_language.publish_targets_aria": _D(
        'Screen-reader label for the group of publishing target buttons on the Publish Dataset page',
        type="string", default='Publishing target', category=UI,
    ),
    "ui_language.publish_target_archive_name": _D(
        'Name on the target button that downloads a local .zip archive on the Publish Dataset page',
        type="string", default='Local archive', category=UI,
    ),
    "ui_language.publish_target_archive_desc": _D(
        'Description under the Local archive target button on the Publish Dataset page',
        type="string", default='Download a .zip — no account needed', category=UI,
    ),
    "ui_language.publish_target_huggingface_desc": _D(
        'Description under the HuggingFace target button on the Publish Dataset page',
        type="string", default='Push as a loadable Dataset', category=UI,
    ),
    "ui_language.publish_target_zenodo_desc": _D(
        'Description under the Zenodo target button on the Publish Dataset page',
        type="string", default='Deposit & mint a DOI', category=UI,
    ),
    "ui_language.publish_hf_repo_label": _D(
        'Label of the HuggingFace repository ID field on the Publish Dataset page',
        type="string", default='Repository ID', category=UI,
    ),
    "ui_language.publish_hf_repo_placeholder": _D(
        'Placeholder example in the HuggingFace repository ID field on the Publish Dataset page',
        type="string", default='your-org/dataset-name', category=UI,
    ),
    "ui_language.publish_hf_token_label": _D(
        'Label of the HuggingFace access token field on the Publish Dataset page',
        type="string", default='Access token', category=UI,
    ),
    "ui_language.publish_hf_token_placeholder": _D(
        'Placeholder in the HuggingFace access token field, noting the HF_TOKEN environment variable alternative',
        type="string", default='hf_… (or HF_TOKEN env)', category=UI,
    ),
    "ui_language.publish_hf_visibility_label": _D(
        'Label of the HuggingFace repository visibility dropdown on the Publish Dataset page',
        type="string", default='Visibility', category=UI,
    ),
    "ui_language.publish_hf_visibility_public": _D(
        'Public option in the HuggingFace visibility dropdown on the Publish Dataset page',
        type="string", default='Public', category=UI,
    ),
    "ui_language.publish_hf_visibility_private": _D(
        'Private option in the HuggingFace visibility dropdown on the Publish Dataset page',
        type="string", default='Private', category=UI,
    ),
    "ui_language.publish_hf_token_hint": _D(
        'Hint under the HuggingFace credential fields on the Publish Dataset page saying the token is not stored',
        type="string", default='The token is used only for this upload and never stored.', category=UI,
    ),
    "ui_language.publish_zenodo_token_label": _D(
        'Label of the Zenodo token field on the Publish Dataset page',
        type="string", default='Zenodo token', category=UI,
    ),
    "ui_language.publish_zenodo_token_placeholder": _D(
        'Placeholder in the Zenodo token field, noting the ZENODO_TOKEN environment variable alternative',
        type="string", default='… (or ZENODO_TOKEN env)', category=UI,
    ),
    "ui_language.publish_zenodo_env_label": _D(
        'Label of the Zenodo environment dropdown (sandbox or production) on the Publish Dataset page',
        type="string", default='Environment', category=UI,
    ),
    "ui_language.publish_zenodo_env_sandbox": _D(
        'Sandbox option in the Zenodo environment dropdown on the Publish Dataset page',
        type="string", default='Sandbox (test)', category=UI,
    ),
    "ui_language.publish_zenodo_env_production": _D(
        'Production option in the Zenodo environment dropdown on the Publish Dataset page',
        type="string", default='Production', category=UI,
    ),
    "ui_language.publish_zenodo_action_label": _D(
        'Label of the Zenodo action dropdown (draft or publish) on the Publish Dataset page',
        type="string", default='Action', category=UI,
    ),
    "ui_language.publish_zenodo_action_draft": _D(
        'Draft-only option in the Zenodo action dropdown on the Publish Dataset page',
        type="string", default='Draft only', category=UI,
    ),
    "ui_language.publish_zenodo_action_publish": _D(
        'Option in the Zenodo action dropdown on the Publish Dataset page that publishes the deposit and mints a DOI',
        type="string", default='Publish (mint DOI)', category=UI,
    ),
    "ui_language.publish_zenodo_hint": _D(
        'Hint under the Zenodo credential fields on the Publish Dataset page about reviewing draft deposits',
        type="string", default='Draft deposits can be reviewed on Zenodo before publishing.', category=UI,
    ),
    "ui_language.publish_step_preprocessing": _D(
        'Heading of the second card on the Publish Dataset page, holding the preprocessing options',
        type="string", default='2 · Preprocessing', category=UI,
    ),
    "ui_language.publish_opt_anonymize": _D(
        'Checkbox label on the Publish Dataset page for anonymizing annotator ids and stripping internal fields',
        type="string", default='Anonymize annotators (A1, A2 …) & strip internal fields', category=UI,
    ),
    "ui_language.publish_opt_annotations": _D(
        'Checkbox label on the Publish Dataset page for including the raw per-annotator split',
        type="string", default='Include raw per-annotator split', category=UI,
    ),
    "ui_language.publish_opt_gold": _D(
        'Checkbox label on the Publish Dataset page for including the aggregated gold split',
        type="string", default='Include aggregated gold split', category=UI,
    ),
    "ui_language.publish_aggregation_label": _D(
        'Label of the aggregation method dropdown on the Publish Dataset page',
        type="string", default='Aggregation', category=UI,
    ),
    "ui_language.publish_aggregation_majority": _D(
        'Majority vote option in the aggregation dropdown on the Publish Dataset page',
        type="string", default='Majority vote', category=UI,
    ),
    "ui_language.publish_aggregation_mean": _D(
        'Mean option (numeric labels) in the aggregation dropdown on the Publish Dataset page',
        type="string", default='Mean (numeric)', category=UI,
    ),
    "ui_language.publish_aggregation_none": _D(
        'No-aggregation option in the aggregation dropdown on the Publish Dataset page',
        type="string", default='None', category=UI,
    ),
    "ui_language.publish_min_annotators_label": _D(
        'Label of the minimum annotators per item field on the Publish Dataset page',
        type="string", default='Min annotators / item', category=UI,
    ),
    "ui_language.publish_opt_spans": _D(
        'Checkbox label on the Publish Dataset page for including the spans split',
        type="string", default='Include spans split', category=UI,
    ),
    "ui_language.publish_opt_items": _D(
        'Checkbox label on the Publish Dataset page for including the source items split',
        type="string", default='Include source items split', category=UI,
    ),
    "ui_language.publish_opt_phase": _D(
        'Checkbox label on the Publish Dataset page for including survey and phase responses, with a PII warning',
        type="string", default='Include survey / phase responses (may contain PII)', category=UI,
    ),
    "ui_language.publish_opt_scrub": _D(
        'Checkbox label on the Publish Dataset page for scrubbing emails and phone numbers from item text',
        type="string", default='Scrub emails / phone numbers from item text', category=UI,
    ),
    "ui_language.publish_opt_media": _D(
        'Checkbox label on the Publish Dataset page for bundling referenced media files',
        type="string", default='Bundle referenced media files', category=UI,
    ),
    "ui_language.publish_splits_label": _D(
        'Label of the train/validation/test split dropdown on the Publish Dataset page',
        type="string", default='Train/val/test split', category=UI,
    ),
    "ui_language.publish_splits_none": _D(
        'Option in the split dropdown on the Publish Dataset page that keeps one combined split',
        type="string", default='No — one combined split', category=UI,
    ),
    "ui_language.publish_splits_90_10": _D(
        'Option in the split dropdown on the Publish Dataset page for a 90/10 train/test split',
        type="string", default='90 / 10 (train/test)', category=UI,
    ),
    "ui_language.publish_format_label": _D(
        'Label of the data file format dropdown on the Publish Dataset page',
        type="string", default='Data format', category=UI,
    ),
    "ui_language.publish_step_metadata": _D(
        'Heading of the third card on the Publish Dataset page, holding the dataset metadata fields',
        type="string", default='3 · Metadata', category=UI,
    ),
    "ui_language.publish_md_title_label": _D(
        'Label of the dataset title field on the Publish Dataset page',
        type="string", default='Title', category=UI,
    ),
    "ui_language.publish_md_description_label": _D(
        'Label of the dataset description field on the Publish Dataset page',
        type="string", default='Description', category=UI,
    ),
    "ui_language.publish_md_license_label": _D(
        'Label of the dataset license dropdown on the Publish Dataset page',
        type="string", default='License', category=UI,
    ),
    "ui_language.publish_md_license_none": _D(
        'Empty choice in the license dropdown on the Publish Dataset page',
        type="string", default='— none —', category=UI,
    ),
    "ui_language.publish_md_version_label": _D(
        'Label of the dataset version field on the Publish Dataset page',
        type="string", default='Version', category=UI,
    ),
    "ui_language.publish_md_authors_label": _D(
        'Label of the authors field on the Publish Dataset page, describing the one-per-line Name; Affiliation; ORCID format',
        type="string", default='Authors (one per line: Name; Affiliation; ORCID)', category=UI,
    ),
    "ui_language.publish_md_keywords_label": _D(
        'Label of the keywords field on the Publish Dataset page',
        type="string", default='Keywords (comma-separated)', category=UI,
    ),
    "ui_language.publish_md_citation_label": _D(
        'Label of the BibTeX citation field on the Publish Dataset page',
        type="string", default='Citation (BibTeX)', category=UI,
    ),
    "ui_language.publish_btn_preview": _D(
        'Button on the Publish Dataset page that renders the dataset card preview',
        type="string", default='Preview README', category=UI,
    ),
    "ui_language.publish_btn_publish": _D(
        'Button on the Publish Dataset page that starts publishing to the chosen target',
        type="string", default='Publish', category=UI,
    ),
    "ui_language.publish_preview_heading": _D(
        'Heading of the preview card on the Publish Dataset page',
        type="string", default='Preview', category=UI,
    ),
    "ui_language.publish_preview_empty": _D(
        'Placeholder in the preview card on the Publish Dataset page before a preview has been built',
        type="string", default='Click “Preview README” to render the dataset card and split counts.', category=UI,
    ),
    "ui_language.publish_result_heading": _D(
        'Heading of the result card shown after a publish run on the Publish Dataset page',
        type="string", default='Result', category=UI,
    ),
    "ui_language.publish_snapshots_heading": _D(
        'Heading of the snapshots card on the Publish Dataset page',
        type="string", default='Snapshots', category=UI,
    ),
    "ui_language.publish_snapshots_hint": _D(
        'Explanation under the Snapshots heading on the Publish Dataset page',
        type="string", default="A snapshot freezes this project's config, data and annotations under an id a paper can cite, with a content hash a reader can check. Publishing freezes one and names it in the dataset card.", category=UI,
    ),
    "ui_language.publish_snap_note_label": _D(
        'Label of the snapshot note field on the Publish Dataset page',
        type="string", default='Note', category=UI,
    ),
    "ui_language.publish_snap_note_placeholder": _D(
        'Placeholder example in the snapshot note field on the Publish Dataset page',
        type="string", default='pilot round finished', category=UI,
    ),
    "ui_language.publish_snap_tag_label": _D(
        'Label of the optional snapshot tag field on the Publish Dataset page',
        type="string", default='Tag (optional)', category=UI,
    ),
    "ui_language.publish_snap_tag_placeholder": _D(
        'Placeholder example in the snapshot tag field on the Publish Dataset page',
        type="string", default='paper-v1', category=UI,
    ),
    "ui_language.publish_btn_snapshot": _D(
        'Button on the Publish Dataset page that freezes a new snapshot',
        type="string", default='Create snapshot', category=UI,
    ),
    "ui_language.publish_col_snapshot": _D(
        'Snapshot id column header in the snapshots table on the Publish Dataset page',
        type="string", default='Snapshot', category=UI,
    ),
    "ui_language.publish_col_created": _D(
        'Creation time column header in the snapshots table on the Publish Dataset page',
        type="string", default='Created', category=UI,
    ),
    "ui_language.publish_col_items": _D(
        'Item count column header in the snapshots table on the Publish Dataset page',
        type="string", default='Items', category=UI,
    ),
    "ui_language.publish_col_annotators": _D(
        'Annotator count column header in the snapshots table on the Publish Dataset page',
        type="string", default='Annotators', category=UI,
    ),
    "ui_language.publish_col_answers": _D(
        'Annotation count column header in the snapshots table on the Publish Dataset page',
        type="string", default='Answers', category=UI,
    ),
    "ui_language.publish_col_note": _D(
        'Note column header in the snapshots table on the Publish Dataset page',
        type="string", default='Note', category=UI,
    ),
    "ui_language.publish_status_building_preview": _D(
        'Status line on the Publish Dataset page while the README preview is being built',
        type="string", default='Building preview…', category=UI,
    ),
    "ui_language.publish_err_preview_failed": _D(
        'Status-line error on the Publish Dataset page when building the preview fails and the server gives no message',
        type="string", default='Preview failed', category=UI,
    ),
    "ui_language.publish_status_preview_ready": _D(
        'Status line on the Publish Dataset page once the preview has been built',
        type="string", default='Preview ready', category=UI,
    ),
    "ui_language.publish_status_preview_ready_warnings": _D(
        "Status line on the Publish Dataset page once the preview has been built with warnings; {warnings} is the server's warning text",
        type="string", default='Preview ready · {warnings}', category=UI,
    ),
    "ui_language.publish_status_starting": _D(
        'Status line on the Publish Dataset page while a publish run is being started',
        type="string", default='Starting…', category=UI,
    ),
    "ui_language.publish_err_could_not_start": _D(
        'Status-line error on the Publish Dataset page when a publish run fails to start and the server gives no message',
        type="string", default='Could not start', category=UI,
    ),
    "ui_language.publish_status_failed": _D(
        'Status line and result-card message on the Publish Dataset page when a publish run fails',
        type="string", default='Failed', category=UI,
    ),
    "ui_language.publish_result_archive_ready": _D(
        'Result-card message on the Publish Dataset page when the local archive is ready; {name} is the archive file name',
        type="string", default='Archive ready: {name}', category=UI,
    ),
    "ui_language.publish_result_download_archive": _D(
        'Result-card button on the Publish Dataset page that downloads the finished archive',
        type="string", default='Download archive', category=UI,
    ),
    "ui_language.publish_result_zenodo_doi": _D(
        'Result-card message on the Publish Dataset page after a Zenodo deposit is published; {doi} is the minted DOI',
        type="string", default='Deposited on Zenodo. DOI: {doi}', category=UI,
    ),
    "ui_language.publish_result_open_zenodo": _D(
        'Result-card button on the Publish Dataset page that opens the published Zenodo record',
        type="string", default='Open on Zenodo', category=UI,
    ),
    "ui_language.publish_result_draft_created": _D(
        'Result-card message on the Publish Dataset page after a Zenodo draft is created; {id} is the deposition number',
        type="string", default='Draft deposition {id} created on Zenodo.', category=UI,
    ),
    "ui_language.publish_result_review_draft": _D(
        'Result-card button on the Publish Dataset page that opens the Zenodo draft for review',
        type="string", default='Review draft', category=UI,
    ),
    "ui_language.publish_result_pushed_hub": _D(
        'Result-card message on the Publish Dataset page after the dataset is pushed to the HuggingFace Hub',
        type="string", default='Pushed to the Hub.', category=UI,
    ),
    "ui_language.publish_result_open_dataset": _D(
        'Result-card button on the Publish Dataset page that opens the dataset on the HuggingFace Hub',
        type="string", default='Open dataset', category=UI,
    ),
    "ui_language.publish_status_working": _D(
        'Status line on the Publish Dataset page while a publish run is in progress; {step} is the current step',
        type="string", default='Working: {step}', category=UI,
    ),
    "ui_language.publish_status_done": _D(
        'Status line on the Publish Dataset page when a publish run succeeds',
        type="string", default='Done', category=UI,
    ),
    "ui_language.publish_status_done_warnings": _D(
        "Status line on the Publish Dataset page when a publish run succeeds with warnings; {warnings} is the server's warning text",
        type="string", default='Done · {warnings}', category=UI,
    ),
    "ui_language.publish_snap_content_hash_title": _D(
        "Tooltip on a snapshot id in the snapshots table on the Publish Dataset page; {hash} is the snapshot's content hash",
        type="string", default='content hash {hash}', category=UI,
    ),
    "ui_language.publish_snapshots_empty": _D(
        'Empty-state row in the snapshots table on the Publish Dataset page',
        type="string", default='No snapshots yet.', category=UI,
    ),
    "ui_language.publish_snapshots_load_error": _D(
        'Error row in the snapshots table on the Publish Dataset page when the list fails to load; {error} is the error message',
        type="string", default='Could not load snapshots: {error}', category=UI,
    ),
    "ui_language.publish_snap_freezing": _D(
        'Status next to the Create snapshot button on the Publish Dataset page while a snapshot is being written',
        type="string", default='Freezing…', category=UI,
    ),
    "ui_language.publish_snap_unchanged": _D(
        "Status next to the Create snapshot button on the Publish Dataset page when nothing changed since the last snapshot; {id} is that snapshot's id",
        type="string", default='Nothing has changed since {id}.', category=UI,
    ),
    "ui_language.publish_snap_written": _D(
        "Status next to the Create snapshot button on the Publish Dataset page after a snapshot is written; {id} is the new snapshot's id",
        type="string", default='Snapshot {id} written.', category=UI,
    ),
    "ui_language.publish_snap_warning": _D(
        'Appended to the snapshot status on the Publish Dataset page when the snapshot has warnings; {warnings} is the warning text',
        type="string", default='Warning: {warnings}', category=UI,
    ),
    "ui_language.labeng_title": _D(
        'Page title and main heading of the admin labeling engine page (the browser tab adds the task name)',
        type="string", default='Labeling engine', category=UI,
    ),
    "ui_language.labeng_off_title": _D(
        'Heading on the labeling engine page when the study has no labeling engine enabled',
        type="string", default='The labeling engine is off', category=UI,
    ),
    "ui_language.labeng_off_body": _D(
        'Explanation under that heading of how to enable the labeling engine; {block} and {enabled} become the config snippets labeling_engine and enabled: true',
        type="string", default='This study does not use the labeling engine. To turn it on, add a {block} block with {enabled}, at least one source and a contract to the config, and restart the server. See the labeling engine documentation.', category=UI,
    ),
    "ui_language.labeng_intro": _D(
        'Introductory paragraph at the top of the labeling engine page',
        type="string", default="Machines label the corpus; the people's labels on a random, blind sample decide which machine labels can be accepted, and with what guarantee. Everything below is computed from those labels: nothing here is a machine grading itself.", category=UI,
    ),
    "ui_language.labeng_overview_title": _D(
        'Heading of the Overview card on the labeling engine page',
        type="string", default='Overview', category=UI,
    ),
    "ui_language.labeng_btn_plan": _D(
        'Button on the labeling engine page that runs a planner pass immediately',
        type="string", default='Run a planner pass now', category=UI,
    ),
    "ui_language.labeng_btn_certify": _D(
        'Button on the labeling engine page that runs certification immediately',
        type="string", default='Certify now', category=UI,
    ),
    "ui_language.labeng_btn_open_certificate": _D(
        'Link button on the labeling engine page that opens the certificate in a new tab',
        type="string", default='Open certificate', category=UI,
    ),
    "ui_language.labeng_certify_note": _D(
        'Note beside the labeling engine action buttons explaining why certification normally runs on its own',
        type="string", default="Certifying with new labels spends part of each contract's error budget (each new look is tested at a stricter level), so it happens on its own as labels arrive.", category=UI,
    ),
    "ui_language.labeng_requests_title": _D(
        'Heading of the Human requests card on the labeling engine page',
        type="string", default='Human requests', category=UI,
    ),
    "ui_language.labeng_requests_intro": _D(
        'Explanation under the Human requests heading on the labeling engine page',
        type="string", default='What people have been asked to label, and why. Calibration, certification and audit requests are random and blind; only those estimate accuracy.', category=UI,
    ),
    "ui_language.labeng_calls_title": _D(
        'Heading of the Model calls card on the labeling engine page',
        type="string", default='Model calls', category=UI,
    ),
    "ui_language.labeng_calls_intro": _D(
        'Explanation under the Model calls heading on the labeling engine page',
        type="string", default='Every request the engine sent to a model, newest first. Prompts and replies are stored as hashes only.', category=UI,
    ),
    "ui_language.labeng_calls_newer": _D(
        'Pager button on the labeling engine page that shows newer model calls',
        type="string", default='Newer', category=UI,
    ),
    "ui_language.labeng_calls_older": _D(
        'Pager button on the labeling engine page that shows older model calls',
        type="string", default='Older', category=UI,
    ),
    "ui_language.labeng_status_met": _D(
        "Contract status chip on the labeling engine page: the contract's guarantee holds",
        type="string", default='met', category=UI,
    ),
    "ui_language.labeng_status_insufficient": _D(
        'Contract status chip on the labeling engine page: not enough labels yet to decide',
        type="string", default='insufficient', category=UI,
    ),
    "ui_language.labeng_status_violated": _D(
        'Contract status chip on the labeling engine page (also the audit-breach chip): the guarantee does not hold',
        type="string", default='violated', category=UI,
    ),
    "ui_language.labeng_status_stale": _D(
        'Contract status chip on the labeling engine page: the result predates the current cascade or labels',
        type="string", default='stale', category=UI,
    ),
    "ui_language.labeng_status_infeasible": _D(
        'Contract status chip on the labeling engine page: the contract cannot be met with the configured sources',
        type="string", default='infeasible', category=UI,
    ),
    "ui_language.labeng_chip_audits_breached": _D(
        'Contract status chip on the labeling engine page for a met contract whose audits were breached; {status} is the status word',
        type="string", default='{status} · audits breached', category=UI,
    ),
    "ui_language.labeng_stat_items": _D(
        'Overview figure label on the labeling engine page: number of items',
        type="string", default='Items', category=UI,
    ),
    "ui_language.labeng_stat_predictions": _D(
        'Overview figure label on the labeling engine page: number of machine predictions',
        type="string", default='Machine predictions', category=UI,
    ),
    "ui_language.labeng_stat_calls": _D(
        'Overview figure label on the labeling engine page: number of model calls',
        type="string", default='Model calls', category=UI,
    ),
    "ui_language.labeng_stat_spend": _D(
        'Overview figure label on the labeling engine page: money spent on model calls',
        type="string", default='Model spend', category=UI,
    ),
    "ui_language.labeng_stat_human_labels": _D(
        'Overview figure label on the labeling engine page: human labels returned so far',
        type="string", default='Human labels returned', category=UI,
    ),
    "ui_language.labeng_value_of_cap": _D(
        'Overview figure on the labeling engine page with its budget cap, such as "$0.12 of $5"; {value} is the amount and {cap} the limit',
        type="string", default='{value} of {cap}', category=UI,
    ),
    "ui_language.labeng_unpriced_note": _D(
        'Note under the model spend figure on the labeling engine page when some calls have no price; {n} is the count',
        type="string", default='{n} calls have no price, so this is a lower bound', category=UI,
    ),
    "ui_language.labeng_requested": _D(
        'Note under the human labels figure on the labeling engine page; {n} is how many labels were requested',
        type="string", default='{n} requested', category=UI,
    ),
    "ui_language.labeng_not_reachable": _D(
        'Contracts table cell on the labeling engine page when no number of extra labels can meet the contract',
        type="string", default='not reachable', category=UI,
    ),
    "ui_language.labeng_about_n": _D(
        'Contracts table cell on the labeling engine page estimating the extra labels needed; {n} is the estimate',
        type="string", default='about {n}', category=UI,
    ),
    "ui_language.labeng_estimates_title": _D(
        "Heading of a ppi contract's estimates table on the labeling engine page; {contract} is the contract id",
        type="string", default='Estimates ({contract})', category=UI,
    ),
    "ui_language.labeng_th_group": _D(
        'Column header in the labeling engine estimates table: the group an estimate is for',
        type="string", default='Group', category=UI,
    ),
    "ui_language.labeng_th_label": _D(
        'Column header in the labeling engine estimates table: the label an estimate is for',
        type="string", default='Label', category=UI,
    ),
    "ui_language.labeng_th_estimate": _D(
        'Column header in the labeling engine estimates table: the point estimate',
        type="string", default='Estimate', category=UI,
    ),
    "ui_language.labeng_th_interval": _D(
        'Column header in the labeling engine estimates table: the confidence interval',
        type="string", default='Interval', category=UI,
    ),
    "ui_language.labeng_th_people_only": _D(
        'Column header in the labeling engine estimates table: the interval from human labels alone',
        type="string", default='People only', category=UI,
    ),
    "ui_language.labeng_th_human_labels": _D(
        'Column header in the labeling engine estimates table: number of human labels',
        type="string", default='Human labels', category=UI,
    ),
    "ui_language.labeng_alert_run_failed": _D(
        "Alert on a labeling engine scheme card when a source's last run failed; {source} is the source id (the server's message may follow)",
        type="string", default='Source {source}: its last run failed', category=UI,
    ),
    "ui_language.labeng_alert_all_errors": _D(
        'Alert on a labeling engine scheme card when every answer from a source was an error; {source} is the source id and {n} the count',
        type="string", default='Source {source}: all {n} answers were errors', category=UI,
    ),
    "ui_language.labeng_risk_empty": _D(
        'Empty state of the error-against-coverage chart on the labeling engine page',
        type="string", default='No held-out (cert) labels yet, so there is nothing to plot.', category=UI,
    ),
    "ui_language.labeng_chart_target": _D(
        'Label on the target line of the error-against-coverage chart; {value} is the target percentage',
        type="string", default='target {value}', category=UI,
    ),
    "ui_language.labeng_risk_aria": _D(
        'Screen-reader label of the error-against-coverage chart; {tier} is the cascade tier',
        type="string", default='Error against coverage for {tier}', category=UI,
    ),
    "ui_language.labeng_axis_accepted": _D(
        'X-axis label of the error-against-coverage chart on the labeling engine page',
        type="string", default='Share of items accepted (cert labels)', category=UI,
    ),
    "ui_language.labeng_axis_error_accepted": _D(
        'Y-axis label of the error-against-coverage chart on the labeling engine page',
        type="string", default='Error among accepted', category=UI,
    ),
    "ui_language.labeng_legend_observed_error": _D(
        'Legend entry of the error-against-coverage chart for the observed error line',
        type="string", default='Observed error', category=UI,
    ),
    "ui_language.labeng_legend_upper_bound": _D(
        'Legend entry of the error-against-coverage chart for the upper-bound line',
        type="string", default="Upper bound at the contract's confidence", category=UI,
    ),
    "ui_language.labeng_legend_target": _D(
        'Legend entry of the error-against-coverage chart for the target line',
        type="string", default='Target', category=UI,
    ),
    "ui_language.labeng_show_table": _D(
        'Toggle under each labeling engine chart that reveals its data as a table',
        type="string", default='Show as a table', category=UI,
    ),
    "ui_language.labeng_th_threshold": _D(
        'Column header in the error-against-coverage data table: confidence threshold',
        type="string", default='Threshold', category=UI,
    ),
    "ui_language.labeng_th_accepted": _D(
        'Column header in the error-against-coverage data table: share of items accepted',
        type="string", default='Accepted', category=UI,
    ),
    "ui_language.labeng_th_error": _D(
        'Column header in the error-against-coverage data table: observed error',
        type="string", default='Error', category=UI,
    ),
    "ui_language.labeng_th_upper_bound": _D(
        'Column header in the error-against-coverage data table: upper bound on the error',
        type="string", default='Upper bound', category=UI,
    ),
    "ui_language.labeng_tip_confidence_at_least": _D(
        'First line of the error-against-coverage chart tooltip; {threshold} is the confidence threshold',
        type="string", default='confidence ≥ {threshold}', category=UI,
    ),
    "ui_language.labeng_tip_accepts": _D(
        'Second line of the error-against-coverage chart tooltip; {coverage} is the share accepted',
        type="string", default='accepts {coverage}', category=UI,
    ),
    "ui_language.labeng_tip_error_bound": _D(
        'Third line of the error-against-coverage chart tooltip; {error} is the observed error and {bound} its upper bound',
        type="string", default='error {error}, bound {bound}', category=UI,
    ),
    "ui_language.labeng_rel_empty": _D(
        'Empty state of a calibration chart on the labeling engine page; {tier} is the cascade tier',
        type="string", default='{tier}: no calibration labels yet.', category=UI,
    ),
    "ui_language.labeng_rel_aria": _D(
        'Screen-reader label of a calibration chart on the labeling engine page; {tier} is the cascade tier',
        type="string", default='Reliability of {tier}', category=UI,
    ),
    "ui_language.labeng_axis_stated_confidence": _D(
        'X-axis label of the calibration chart on the labeling engine page',
        type="string", default='Stated confidence', category=UI,
    ),
    "ui_language.labeng_axis_share_correct": _D(
        'Y-axis label of the calibration chart on the labeling engine page',
        type="string", default='Share correct', category=UI,
    ),
    "ui_language.labeng_rel_legend": _D(
        'Legend under a calibration chart; {tier} is the tier, {ece} and {brier} the scores, {n} the label count',
        type="string", default='{tier}: ECE {ece}, Brier {brier}, {n} labels; paler bars hold fewer than 20', category=UI,
    ),
    "ui_language.labeng_legend_perfect_calibration": _D(
        'Legend entry of the calibration chart for the diagonal reference line',
        type="string", default='Perfect calibration', category=UI,
    ),
    "ui_language.labeng_th_confidence": _D(
        'Column header in the calibration data table: confidence bin',
        type="string", default='Confidence', category=UI,
    ),
    "ui_language.labeng_th_labels": _D(
        'Column header in the calibration data table: number of labels in the bin',
        type="string", default='Labels', category=UI,
    ),
    "ui_language.labeng_th_mean_confidence": _D(
        'Column header in the calibration data table: mean stated confidence in the bin',
        type="string", default='Mean confidence', category=UI,
    ),
    "ui_language.labeng_th_share_correct": _D(
        'Column header in the calibration data table: share of labels in the bin that were correct',
        type="string", default='Share correct', category=UI,
    ),
    "ui_language.labeng_tip_confidence_range": _D(
        'First line of the calibration chart tooltip; {lo} and {hi} bound the confidence bin',
        type="string", default='confidence {lo}–{hi}', category=UI,
    ),
    "ui_language.labeng_tip_labels_correct": _D(
        'Second line of the calibration chart tooltip; {n} is the label count and {share} the share correct',
        type="string", default='{n} labels, {share} correct', category=UI,
    ),
    "ui_language.labeng_scheme_unsupported": _D(
        'Alert on a labeling engine scheme card when no source in the cascade can label the scheme',
        type="string", default='No source in the cascade can label this scheme, so its contracts never run.', category=UI,
    ),
    "ui_language.labeng_no_auto_accept": _D(
        'Note on a labeling engine scheme card when machine labels are held back; {contracts} lists the unmet contracts',
        type="string", default='No machine label is accepted on this scheme until every selective-risk contract is met. Not met: {contracts}.', category=UI,
    ),
    "ui_language.labeng_infeasible_note": _D(
        'Follow-on note on a labeling engine scheme card naming contracts that cannot be met; {contracts} lists them',
        type="string", default='{contracts} cannot be met with these sources: loosen or remove it, or change the cascade. Until then the remaining items go to people.', category=UI,
    ),
    "ui_language.labeng_cascade": _D(
        'Line on a labeling engine scheme card listing the cascade tiers; {tiers} is the arrow-separated list',
        type="string", default='Cascade: {tiers}.', category=UI,
    ),
    "ui_language.labeng_cascade_none": _D(
        'Stands in for the tier list on a labeling engine scheme card when the cascade is empty',
        type="string", default='none', category=UI,
    ),
    "ui_language.labeng_labels_resolved": _D(
        'Line on a labeling engine scheme card counting resolved labels; {labels} is the list of counts',
        type="string", default='Labels: {labels}.', category=UI,
    ),
    "ui_language.labeng_labels_none": _D(
        'Stands in for the label counts on a labeling engine scheme card when nothing is resolved yet',
        type="string", default='none resolved yet', category=UI,
    ),
    "ui_language.labeng_contracts_title": _D(
        'Heading of the contracts table on a labeling engine scheme card',
        type="string", default='Contracts', category=UI,
    ),
    "ui_language.labeng_th_contract": _D(
        'Column header in the labeling engine contracts table: contract id',
        type="string", default='Contract', category=UI,
    ),
    "ui_language.labeng_th_kind": _D(
        'Column header in the labeling engine contracts table: contract kind',
        type="string", default='Kind', category=UI,
    ),
    "ui_language.labeng_th_coverage": _D(
        'Column header in the labeling engine contracts table: share of items covered',
        type="string", default='Coverage', category=UI,
    ),
    "ui_language.labeng_th_look": _D(
        'Column header in the labeling engine contracts table: how many times the contract has been tested',
        type="string", default='Look', category=UI,
    ),
    "ui_language.labeng_th_more_labels": _D(
        'Column header in the labeling engine contracts table: estimated extra labels needed',
        type="string", default='More labels needed', category=UI,
    ),
    "ui_language.labeng_risk_title": _D(
        'Heading of the error-against-coverage chart on a labeling engine scheme card',
        type="string", default='Error against coverage', category=UI,
    ),
    "ui_language.labeng_calibration_title": _D(
        'Heading of the calibration charts on a labeling engine scheme card',
        type="string", default='Calibration', category=UI,
    ),
    "ui_language.labeng_drift_within": _D(
        'Chip in the audits list on a labeling engine scheme card when audited error is within target',
        type="string", default='within target', category=UI,
    ),
    "ui_language.labeng_drift_too_few": _D(
        'Chip in the audits list on a labeling engine scheme card when there are too few audits to judge',
        type="string", default='too few audits', category=UI,
    ),
    "ui_language.labeng_drift_title": _D(
        'Heading of the audits list on a labeling engine scheme card',
        type="string", default='Audits of accepted labels', category=UI,
    ),
    "ui_language.labeng_th_purpose": _D(
        'Column header in the labeling engine human requests table: why the labels were requested',
        type="string", default='Purpose', category=UI,
    ),
    "ui_language.labeng_req_open": _D(
        'Column header in the labeling engine human requests table: open requests',
        type="string", default='open', category=UI,
    ),
    "ui_language.labeng_req_assigned": _D(
        'Column header in the labeling engine human requests table: assigned requests',
        type="string", default='assigned', category=UI,
    ),
    "ui_language.labeng_req_done": _D(
        'Column header in the labeling engine human requests table: completed requests',
        type="string", default='done', category=UI,
    ),
    "ui_language.labeng_req_expired": _D(
        'Column header in the labeling engine human requests table: expired requests',
        type="string", default='expired', category=UI,
    ),
    "ui_language.labeng_req_cancelled": _D(
        'Column header in the labeling engine human requests table: cancelled requests',
        type="string", default='cancelled', category=UI,
    ),
    "ui_language.labeng_requests_empty": _D(
        'Empty state of the human requests table on the labeling engine page',
        type="string", default='No requests yet. The planner opens the first calibration sample once the machines have labeled the items.', category=UI,
    ),
    "ui_language.labeng_th_model": _D(
        'Column header in the labeling engine model calls table: model name',
        type="string", default='Model', category=UI,
    ),
    "ui_language.labeng_th_latency": _D(
        'Column header in the labeling engine model calls table: response time',
        type="string", default='Latency', category=UI,
    ),
    "ui_language.labeng_th_tokens": _D(
        'Column header in the labeling engine model calls table: input and output token counts',
        type="string", default='Tokens in / out', category=UI,
    ),
    "ui_language.labeng_th_cost": _D(
        'Column header in the labeling engine model calls table: cost of the call',
        type="string", default='Cost', category=UI,
    ),
    "ui_language.labeng_th_cache": _D(
        'Column header in the labeling engine model calls table: whether the cache answered',
        type="string", default='Cache', category=UI,
    ),
    "ui_language.labeng_th_note": _D(
        'Column header in the labeling engine model calls table: errors and redactions',
        type="string", default='Note', category=UI,
    ),
    "ui_language.labeng_tokens_estimated": _D(
        'Marker after token counts in the labeling engine model calls table when the counts are estimated',
        type="string", default='(est.)', category=UI,
    ),
    "ui_language.labeng_cost_unpriced": _D(
        'Cost cell in the labeling engine model calls table when the model has no price',
        type="string", default='unpriced', category=UI,
    ),
    "ui_language.labeng_cache_hit": _D(
        'Cache cell in the labeling engine model calls table when the cache answered the call',
        type="string", default='hit', category=UI,
    ),
    "ui_language.labeng_redacted": _D(
        'Note cell in the labeling engine model calls table when the prompt was redacted; {categories} lists what was redacted',
        type="string", default='redacted {categories}', category=UI,
    ),
    "ui_language.labeng_calls_empty": _D(
        'Empty state of the model calls table on the labeling engine page',
        type="string", default='No model calls yet.', category=UI,
    ),
    "ui_language.labeng_calls_position": _D(
        'Pager position under the labeling engine model calls table; {from} and {to} bound the page and {total} is the count',
        type="string", default='Calls {from}–{to} of {total}', category=UI,
    ),
    "ui_language.labeng_action_plan": _D(
        'Name of the planner action in labeling engine status messages, filled into {action}',
        type="string", default='Planner pass', category=UI,
    ),
    "ui_language.labeng_action_certify": _D(
        'Name of the certification action in labeling engine status messages, filled into {action}',
        type="string", default='Certification', category=UI,
    ),
    "ui_language.labeng_action_running": _D(
        'Status line on the labeling engine page while an action runs; {action} is the action name',
        type="string", default='{action}…', category=UI,
    ),
    "ui_language.labeng_action_done": _D(
        'Status line on the labeling engine page when an action finishes; {action} is the action name',
        type="string", default='{action}: done.', category=UI,
    ),
    "ui_language.labeng_action_failed": _D(
        "Error line on the labeling engine page when an action fails; {action} is the action name and {error} the server's message",
        type="string", default='{action} failed: {error}', category=UI,
    ),
    "ui_language.iaa_meta_overlap_one": _D(
        'Opening line of the IAA page when exactly one overlap-sample item is at its annotator cap; {n} is the count',
        type="string", default='Overlap sample — {n} item at cap.', category=UI,
    ),
    "ui_language.iaa_meta_overlap_other": _D(
        'Opening line of the IAA page when zero or several overlap-sample items are at their annotator cap; {n} is the count',
        type="string", default='Overlap sample — {n} items at cap.', category=UI,
    ),
    "ui_language.iaa_meta_below_cap_one": _D(
        'Sentence on the IAA page when one item has several annotators but is short of the cap; {n} is the count',
        type="string", default='{n} more has more than one annotator but is still short of the cap, so it is not scored yet.', category=UI,
    ),
    "ui_language.iaa_meta_below_cap_other": _D(
        'Sentence on the IAA page when several items have several annotators but are short of the cap; {n} is the count',
        type="string", default='{n} more have more than one annotator but are still short of the cap, so they are not scored yet.', category=UI,
    ),
    "ui_language.iaa_meta_uncapped_one": _D(
        'Sentence on the IAA page when one item has several annotators and the study sets no per-item cap; {n} is the count',
        type="string", default='{n} item has more than one annotator, but the study sets no per-item cap (num_annotators_per_item), so it is not scored: agreement is computed on items that reached their cap.', category=UI,
    ),
    "ui_language.iaa_meta_uncapped_other": _D(
        'Sentence on the IAA page when several items have several annotators and the study sets no per-item cap; {n} is the count',
        type="string", default='{n} items have more than one annotator, but the study sets no per-item cap (num_annotators_per_item), so they are not scored: agreement is computed on items that reached their cap.', category=UI,
    ),
    "ui_language.iaa_machine_excluded_title": _D(
        'Bold lead-in of the IAA page note about declared machine raters being left out of the figures',
        type="string", default='Human annotators only.', category=UI,
    ),
    "ui_language.iaa_machine_excluded_one": _D(
        'IAA page note when one declared machine rater is excluded; {n} is the count and {names} the rater names',
        type="string", default='{n} declared machine rater excluded from the figures above: {names}.', category=UI,
    ),
    "ui_language.iaa_machine_excluded_other": _D(
        'IAA page note when several declared machine raters are excluded; {n} is the count and {names} the rater names',
        type="string", default='{n} declared machine raters excluded from the figures above: {names}.', category=UI,
    ),
    "ui_language.iaa_band_agreement": _D(
        'Screen-reader text after a banded IAA metric value; {band} is the band word such as strong or poor',
        type="string", default='{band} agreement', category=UI,
    ),
    "ui_language.iaa_drift_trigger_detail": _D(
        'Detail after Re-calibration suggested on the IAA page; {schema} is the schema, {drop} the percent drop, {metric} the metric, {latest} and {baseline} its values',
        type="string", default='{schema} {drop}% below the project baseline ({metric} {latest} vs {baseline}).', category=UI,
    ),
    "ui_language.iaa_drift_revision": _D(
        'A codebook revision marker on the IAA agreement-over-time card; {n} is the revision number',
        type="string", default='r{n}', category=UI,
    ),
    "ui_language.collab_admin_page_title": _D(
        'Browser tab title of the live-sessions admin page, followed by the task name',
        type="string", default='Live sessions (admin)', category=UI,
    ),
    "ui_language.collab_admin_heading": _D(
        'Main heading of the live-sessions admin page',
        type="string", default='Live sessions', category=UI,
    ),
    "ui_language.collab_admin_lobby_link": _D(
        'Header link from the live-sessions admin page back to the live-session lobby',
        type="string", default='Lobby', category=UI,
    ),
    "ui_language.collab_admin_dashboard_link": _D(
        'Header link from the live-sessions admin page to the admin dashboard',
        type="string", default='Admin dashboard', category=UI,
    ),
    "ui_language.collab_admin_intro": _D(
        'Introductory paragraph on the live-sessions admin page; {watch} and {replay} are replaced with the bold Watch and Replay button names',
        type="string", default="Every session on this server, refreshed every few seconds. {watch} joins a session read-only: you see its pages and panel as members do, and members see you listed as an observer. {replay} steps through an item's history.", category=UI,
    ),
    "ui_language.collab_admin_watch": _D(
        'Button on a session card of the live-sessions admin page that joins an open session read-only (also bolded in the intro)',
        type="string", default='Watch', category=UI,
    ),
    "ui_language.collab_admin_replay": _D(
        'Button on a session card of the live-sessions admin page that opens the item-history replay (also bolded in the intro)',
        type="string", default='Replay', category=UI,
    ),
    "ui_language.collab_admin_member_leader": _D(
        'Member-table row name on the live-sessions admin page for the session leader; {user} is the username',
        type="string", default='{user} (leader)', category=UI,
    ),
    "ui_language.collab_admin_member_left": _D(
        'Role cell in the live-sessions admin member table for a member who has left the session',
        type="string", default='left', category=UI,
    ),
    "ui_language.collab_admin_role_leader": _D(
        'Display name of the leader role in the live-sessions admin member table',
        type="string", default='leader', category=UI,
    ),
    "ui_language.collab_admin_role_member": _D(
        'Display name of the member role in the live-sessions admin member table',
        type="string", default='member', category=UI,
    ),
    "ui_language.collab_admin_role_observer": _D(
        'Display name of the observer role in the live-sessions admin member table',
        type="string", default='observer', category=UI,
    ),
    "ui_language.collab_admin_presence_online": _D(
        'Now cell in the live-sessions admin member table for an online member; {item} is the item they have open',
        type="string", default='online · item {item}', category=UI,
    ),
    "ui_language.collab_admin_presence_away": _D(
        'Now cell in the live-sessions admin member table for a member who is not online',
        type="string", default='away', category=UI,
    ),
    "ui_language.collab_admin_stat_items_answered": _D(
        'Caption under the answered/total count on a live-sessions admin session card',
        type="string", default='items answered', category=UI,
    ),
    "ui_language.collab_admin_stat_signed_off": _D(
        'Caption under the signed-off/total count on a live-sessions admin session card',
        type="string", default='signed off', category=UI,
    ),
    "ui_language.collab_admin_stat_changes": _D(
        'Caption under the edit count on a live-sessions admin session card',
        type="string", default='changes', category=UI,
    ),
    "ui_language.collab_admin_stat_replaced_teammate": _D(
        "Caption under the conflict count (answers that overwrote a teammate's) on a live-sessions admin session card",
        type="string", default='replaced a teammate', category=UI,
    ),
    "ui_language.collab_admin_stat_blind_agreement": _D(
        'Caption under the blind-first agreement percentage on a live-sessions admin session card',
        type="string", default='agreement before discussion', category=UI,
    ),
    "ui_language.collab_admin_status_open": _D(
        'Display name of the open session status in the session meta line on the live-sessions admin page',
        type="string", default='open', category=UI,
    ),
    "ui_language.collab_admin_status_closed": _D(
        'Display name of the closed session status in the session meta line on the live-sessions admin page',
        type="string", default='closed', category=UI,
    ),
    "ui_language.collab_admin_mode_follow": _D(
        'Display name of the follow navigation mode in the session meta line on the live-sessions admin page',
        type="string", default='follow', category=UI,
    ),
    "ui_language.collab_admin_mode_free": _D(
        'Display name of the free navigation mode in the session meta line on the live-sessions admin page',
        type="string", default='free', category=UI,
    ),
    "ui_language.collab_admin_tag_blind_first": _D(
        'Tag in the session meta line on the live-sessions admin page when the session collects blind answers first',
        type="string", default='blind first', category=UI,
    ),
    "ui_language.collab_admin_tag_signoff": _D(
        'Tag in the session meta line on the live-sessions admin page when the session requires sign-off',
        type="string", default='sign-off', category=UI,
    ),
    "ui_language.collab_admin_col_member": _D(
        'Member-table column header (username) on the live-sessions admin page',
        type="string", default='Member', category=UI,
    ),
    "ui_language.collab_admin_col_role": _D(
        'Member-table column header (session role) on the live-sessions admin page',
        type="string", default='Role', category=UI,
    ),
    "ui_language.collab_admin_col_now": _D(
        'Member-table column header (current presence) on the live-sessions admin page',
        type="string", default='Now', category=UI,
    ),
    "ui_language.collab_admin_col_edits": _D(
        'Member-table column header (edit count) on the live-sessions admin page',
        type="string", default='Edits', category=UI,
    ),
    "ui_language.collab_admin_col_replaced": _D(
        'Member-table column header (overwrote / overwritten counts) on the live-sessions admin page',
        type="string", default='Replaced / replaced by', category=UI,
    ),
    "ui_language.collab_admin_col_replaced_title": _D(
        'Tooltip on the Replaced / replaced by column header of the live-sessions admin member table',
        type="string", default="Times they replaced a teammate's value / had theirs replaced", category=UI,
    ),
    "ui_language.collab_admin_col_undos": _D(
        'Member-table column header (undo count) on the live-sessions admin page',
        type="string", default='Undos', category=UI,
    ),
    "ui_language.collab_admin_col_messages": _D(
        'Member-table column header (chat and discussion messages) on the live-sessions admin page',
        type="string", default='Messages', category=UI,
    ),
    "ui_language.collab_admin_col_ready_marks": _D(
        'Member-table column header (sign-off count) on the live-sessions admin page',
        type="string", default='Ready marks', category=UI,
    ),
    "ui_language.collab_admin_col_own_answer_kept": _D(
        'Member-table column header (share of blind answers kept) on the live-sessions admin page',
        type="string", default='Own answer kept', category=UI,
    ),
    "ui_language.collab_admin_col_own_answer_kept_title": _D(
        'Tooltip on the Own answer kept column header of the live-sessions admin member table',
        type="string", default='Share of their own (blind) answers the team kept', category=UI,
    ),
    "ui_language.collab_admin_col_time_on_items": _D(
        'Member-table column header (time spent on items) on the live-sessions admin page',
        type="string", default='Time on items', category=UI,
    ),
    "ui_language.collab_admin_no_sessions": _D(
        'Empty state on the live-sessions admin page when no sessions exist',
        type="string", default='No sessions yet. Configured teams appear here once the server starts; lobby sessions once someone starts one.', category=UI,
    ),
    "ui_language.collab_admin_load_error": _D(
        'Error shown on the live-sessions admin page when the overview request fails; {error} is the error message',
        type="string", default='Could not load sessions: {error}', category=UI,
    ),
    "ui_language.reviewboard_title": _D(
        'Heading of the review board admin page, also used in its browser tab title before the task name',
        type="string", default='Review Board', category=UI,
    ),
    "ui_language.reviewboard_lede": _D(
        'Introductory paragraph on the review board; {flow} becomes the bold state flow, {adjudication_link} the link to the adjudication page, and {routing_key} the review_workflow.routing config key in code font',
        type="string", default='Route instances through the review workflow: {flow}. Assign reviewers, bump priorities, and hand disagreements to the {adjudication_link}. Routing rules in {routing_key} pre-sort new items.', category=UI,
    ),
    "ui_language.reviewboard_lede_flow": _D(
        'Bold state flow inserted at {flow} in the review board introduction',
        type="string", default='pending → in review → needs second → adjudication → done', category=UI,
    ),
    "ui_language.reviewboard_lede_adjudication_link": _D(
        'Text of the adjudication-page link inserted at {adjudication_link} in the review board introduction',
        type="string", default='adjudication UI', category=UI,
    ),
    "ui_language.reviewboard_state_pending": _D(
        'Review board column title and move-button label for the pending state',
        type="string", default='Pending', category=UI,
    ),
    "ui_language.reviewboard_state_in_review": _D(
        'Review board column title and move-button label for the in-review state',
        type="string", default='In review', category=UI,
    ),
    "ui_language.reviewboard_state_needs_second": _D(
        'Review board column title and move-button label for the needs-second-review state',
        type="string", default='Needs second', category=UI,
    ),
    "ui_language.reviewboard_state_adjudication": _D(
        'Review board column title and move-button label for the adjudication state',
        type="string", default='Adjudication', category=UI,
    ),
    "ui_language.reviewboard_state_done": _D(
        'Review board column title and move-button label for the done state',
        type="string", default='Done', category=UI,
    ),
    "ui_language.reviewboard_rework_open_title": _D(
        'Tooltip on the rework pill of a review board card',
        type="string", default='Open rework requests', category=UI,
    ),
    "ui_language.reviewboard_rework_open": _D(
        'Pill on a review board card with one open rework request',
        type="string", default='rework open', category=UI,
    ),
    "ui_language.reviewboard_rework_open_count": _D(
        'Pill on a review board card with several open rework requests; {count} is the number',
        type="string", default='rework open ×{count}', category=UI,
    ),
    "ui_language.reviewboard_assignee": _D(
        'Tooltip on the assignee dropdown of a review board card',
        type="string", default='Assignee', category=UI,
    ),
    "ui_language.reviewboard_assignee_for": _D(
        'Accessible label of the assignee dropdown on a review board card; {item} is the instance id',
        type="string", default='Assignee for {item}', category=UI,
    ),
    "ui_language.reviewboard_unassigned": _D(
        'Empty choice in the assignee dropdown of a review board card',
        type="string", default='unassigned', category=UI,
    ),
    "ui_language.reviewboard_assign_failed": _D(
        'Review board status line when assigning a reviewer fails; {error} is the error',
        type="string", default='Assign failed: {error}', category=UI,
    ),
    "ui_language.reviewboard_open_adjudication": _D(
        'Link on a review board card in the adjudication column that opens the item in the adjudication page',
        type="string", default='open ↗', category=UI,
    ),
    "ui_language.reviewboard_move_failed": _D(
        'Review board status line when moving a card to another state fails; {error} is the error',
        type="string", default='Move failed: {error}', category=UI,
    ),
    "ui_language.reviewboard_send_back": _D(
        'Button on a review board card that opens the send-back-for-rework form',
        type="string", default='Send back for rework', category=UI,
    ),
    "ui_language.reviewboard_send_back_annotator_label": _D(
        'Accessible label of the annotator dropdown in the review board rework form; {item} is the instance id',
        type="string", default='Annotator to send {item} back to', category=UI,
    ),
    "ui_language.reviewboard_rework_note_placeholder": _D(
        'Placeholder of the note field in the review board rework form',
        type="string", default='What needs rework?', category=UI,
    ),
    "ui_language.reviewboard_rework_note_label": _D(
        'Accessible label of the note field in the review board rework form',
        type="string", default='Note to the annotator', category=UI,
    ),
    "ui_language.reviewboard_send": _D(
        'Submit button of the review board rework form',
        type="string", default='Send', category=UI,
    ),
    "ui_language.reviewboard_sent_back": _D(
        'Review board status line after an item is sent back for rework; {item} is the instance id, {annotator} the annotator',
        type="string", default='Sent {item} back to {annotator}.', category=UI,
    ),
    "ui_language.reviewboard_sent_back_reopened": _D(
        'Review board status line after an item is sent back for rework to an annotator whose finished queue was reopened; {item} is the instance id, {annotator} the annotator',
        type="string", default='Sent {item} back to {annotator} (their finished queue was reopened).', category=UI,
    ),
    "ui_language.reviewboard_send_back_failed": _D(
        'Review board status line when sending an item back for rework fails; {error} is the error',
        type="string", default='Send back failed: {error}', category=UI,
    ),
    "ui_language.reviewboard_column_empty": _D(
        'Placeholder in a review board column with no items',
        type="string", default='empty', category=UI,
    ),
    "ui_language.reviewboard_load_failed": _D(
        'Review board status line when the board request fails; {error} is the error',
        type="string", default='Failed to load board: {error}', category=UI,
    ),
    "ui_language.iaa_kind_nominal": _D(
        "Schema kind tag on /admin/iaa for the 'nominal' measurement kind (shown next to the annotation type)",
        type="string", default='nominal', category=UI,
    ),
    "ui_language.iaa_kind_ordinal": _D(
        "Schema kind tag on /admin/iaa for the 'ordinal' measurement kind (shown next to the annotation type)",
        type="string", default='ordinal', category=UI,
    ),
    "ui_language.iaa_kind_continuous": _D(
        "Schema kind tag on /admin/iaa for the 'continuous' measurement kind (shown next to the annotation type)",
        type="string", default='continuous', category=UI,
    ),
    "ui_language.iaa_kind_multilabel": _D(
        "Schema kind tag on /admin/iaa for the 'multilabel' measurement kind (shown next to the annotation type)",
        type="string", default='multilabel', category=UI,
    ),
    "ui_language.iaa_kind_matrix": _D(
        "Schema kind tag on /admin/iaa for the 'matrix' measurement kind (shown next to the annotation type)",
        type="string", default='matrix', category=UI,
    ),
    "ui_language.iaa_kind_ranking": _D(
        "Schema kind tag on /admin/iaa for the 'ranking' measurement kind (shown next to the annotation type)",
        type="string", default='ranking', category=UI,
    ),
    "ui_language.iaa_kind_span": _D(
        "Schema kind tag on /admin/iaa for the 'span' measurement kind (shown next to the annotation type)",
        type="string", default='span', category=UI,
    ),
    "ui_language.iaa_kind_geometry": _D(
        "Schema kind tag on /admin/iaa for the 'geometry' measurement kind (shown next to the annotation type)",
        type="string", default='geometry', category=UI,
    ),
    "ui_language.iaa_kind_temporal": _D(
        "Schema kind tag on /admin/iaa for the 'temporal' measurement kind (shown next to the annotation type)",
        type="string", default='temporal', category=UI,
    ),
    "ui_language.iaa_kind_episode": _D(
        "Schema kind tag on /admin/iaa for the 'episode' measurement kind (shown next to the annotation type)",
        type="string", default='episode', category=UI,
    ),
    "ui_language.iaa_kind_rollout": _D(
        "Schema kind tag on /admin/iaa for the 'rollout' measurement kind (shown next to the annotation type)",
        type="string", default='rollout', category=UI,
    ),
    "ui_language.iaa_kind_caption": _D(
        "Schema kind tag on /admin/iaa for the 'caption' measurement kind (shown next to the annotation type)",
        type="string", default='caption', category=UI,
    ),
    "ui_language.iaa_kind_grounding": _D(
        "Schema kind tag on /admin/iaa for the 'grounding' measurement kind (shown next to the annotation type)",
        type="string", default='grounding', category=UI,
    ),
    "ui_language.iaa_kind_spatial": _D(
        "Schema kind tag on /admin/iaa for the 'spatial' measurement kind (shown next to the annotation type)",
        type="string", default='spatial', category=UI,
    ),
    "ui_language.iaa_kind_volume": _D(
        "Schema kind tag on /admin/iaa for the 'volume' measurement kind (shown next to the annotation type)",
        type="string", default='volume', category=UI,
    ),
    "ui_language.iaa_kind_segments": _D(
        "Schema kind tag on /admin/iaa for the 'segments' measurement kind (shown next to the annotation type)",
        type="string", default='segments', category=UI,
    ),
    "ui_language.iaa_kind_trace": _D(
        "Schema kind tag on /admin/iaa for the 'trace' measurement kind (shown next to the annotation type)",
        type="string", default='trace', category=UI,
    ),
    "ui_language.iaa_kind_gloss": _D(
        "Schema kind tag on /admin/iaa for the 'gloss' measurement kind (shown next to the annotation type)",
        type="string", default='gloss', category=UI,
    ),
    "ui_language.iaa_kind_relation": _D(
        "Schema kind tag on /admin/iaa for the 'relation' measurement kind (shown next to the annotation type)",
        type="string", default='relation', category=UI,
    ),
    "ui_language.iaa_kind_coreference": _D(
        "Schema kind tag on /admin/iaa for the 'coreference' measurement kind (shown next to the annotation type)",
        type="string", default='coreference', category=UI,
    ),
    "ui_language.iaa_kind_event": _D(
        "Schema kind tag on /admin/iaa for the 'event' measurement kind (shown next to the annotation type)",
        type="string", default='event', category=UI,
    ),
    "ui_language.iaa_kind_text": _D(
        "Schema kind tag on /admin/iaa for the 'text' measurement kind (shown next to the annotation type)",
        type="string", default='text', category=UI,
    ),
    "ui_language.iaa_kind_unsupported": _D(
        "Schema kind tag on /admin/iaa for the 'unsupported' measurement kind (shown next to the annotation type)",
        type="string", default='unsupported', category=UI,
    ),
    "ui_language.iaa_drift_reason_no_capped_items": _D(
        'Agreement-over-time panel on /admin/iaa when it has nothing to chart (no capped items)',
        type="string", default='No item has reached its annotator cap yet, so there is no agreement to track over time.', category=UI,
    ),
    "ui_language.iaa_drift_reason_no_timestamps": _D(
        'Agreement-over-time panel on /admin/iaa when it has nothing to chart (no timestamps)',
        type="string", default='None of the overlapping items carry a timestamp, so they cannot be placed on a timeline. This is expected for annotations imported from another tool rather than made here.', category=UI,
    ),
    "ui_language.iaa_drift_reason_single_window": _D(
        'Agreement-over-time panel on /admin/iaa when it has nothing to chart (single window)',
        type="string", default='All the completed items fall in a single window, so there is nothing to compare against.', category=UI,
    ),
    "ui_language.iaa_drift_note_total_agreement": _D(
        'Short note in an agreement-over-time cell on /admin/iaa whose value is undefined (total agreement)',
        type="string", default='total agreement', category=UI,
    ),
    "ui_language.iaa_drift_footnote_total_agreement": _D(
        "Footnote under the agreement-over-time table explaining the 'total agreement' cell note",
        type="string", default='every annotator chose the same label on every item in this window, so a chance-corrected coefficient has no disagreement to correct for and is undefined. This is the best case, not missing data.', category=UI,
    ),
    "ui_language.iaa_drift_note_no_overlap": _D(
        'Short note in an agreement-over-time cell on /admin/iaa whose value is undefined (no overlap)',
        type="string", default='no overlap', category=UI,
    ),
    "ui_language.iaa_drift_footnote_no_overlap": _D(
        "Footnote under the agreement-over-time table explaining the 'no overlap' cell note",
        type="string", default='fewer than two annotators overlapped on these items, so agreement cannot be computed.', category=UI,
    ),
    "ui_language.iaa_drift_note_no_items": _D(
        'Short note in an agreement-over-time cell on /admin/iaa whose value is undefined (no items)',
        type="string", default='no items', category=UI,
    ),
    "ui_language.iaa_drift_footnote_no_items": _D(
        "Footnote under the agreement-over-time table explaining the 'no items' cell note",
        type="string", default='no items fell in this window.', category=UI,
    ),
    "ui_language.iaa_drift_note_undefined": _D(
        'Short note in an agreement-over-time cell on /admin/iaa whose value is undefined (undefined)',
        type="string", default='undefined', category=UI,
    ),
    "ui_language.iaa_drift_footnote_undefined": _D(
        "Footnote under the agreement-over-time table explaining the 'undefined' cell note",
        type="string", default="the metric is undefined for this window's data, most often because one label accounts for every judgement in it.", category=UI,
    ),
    "ui_language.admin_phase_login": _D(
        "Admin dashboard: the 'login' workflow phase as shown in the Annotators and Crowdsourcing tables",
        type="string", default='login', category=UI,
    ),
    "ui_language.admin_phase_consent": _D(
        "Admin dashboard: the 'consent' workflow phase as shown in the Annotators and Crowdsourcing tables",
        type="string", default='consent', category=UI,
    ),
    "ui_language.admin_phase_prestudy": _D(
        "Admin dashboard: the 'prestudy' workflow phase as shown in the Annotators and Crowdsourcing tables",
        type="string", default='prestudy', category=UI,
    ),
    "ui_language.admin_phase_instructions": _D(
        "Admin dashboard: the 'instructions' workflow phase as shown in the Annotators and Crowdsourcing tables",
        type="string", default='instructions', category=UI,
    ),
    "ui_language.admin_phase_training": _D(
        "Admin dashboard: the 'training' workflow phase as shown in the Annotators and Crowdsourcing tables",
        type="string", default='training', category=UI,
    ),
    "ui_language.admin_phase_annotation": _D(
        "Admin dashboard: the 'annotation' workflow phase as shown in the Annotators and Crowdsourcing tables",
        type="string", default='annotation', category=UI,
    ),
    "ui_language.admin_phase_poststudy": _D(
        "Admin dashboard: the 'poststudy' workflow phase as shown in the Annotators and Crowdsourcing tables",
        type="string", default='poststudy', category=UI,
    ),
    "ui_language.admin_phase_done": _D(
        "Admin dashboard: the 'done' workflow phase as shown in the Annotators and Crowdsourcing tables",
        type="string", default='done', category=UI,
    ),
    "ui_language.admin_suspicion_not_enough_data": _D(
        "Admin dashboard Crowdsourcing table: the 'Not enough data' suspicion level",
        type="string", default='Not enough data', category=UI,
    ),
    "ui_language.admin_suspicion_normal": _D(
        "Admin dashboard Crowdsourcing table: the 'Normal' suspicion level",
        type="string", default='Normal', category=UI,
    ),
    "ui_language.admin_suspicion_low": _D(
        "Admin dashboard Crowdsourcing table: the 'Low' suspicion level",
        type="string", default='Low', category=UI,
    ),
    "ui_language.admin_suspicion_medium": _D(
        "Admin dashboard Crowdsourcing table: the 'Medium' suspicion level",
        type="string", default='Medium', category=UI,
    ),
    "ui_language.admin_suspicion_high": _D(
        "Admin dashboard Crowdsourcing table: the 'High' suspicion level",
        type="string", default='High', category=UI,
    ),
    "ui_language.admin_suspicion_very_high": _D(
        "Admin dashboard Crowdsourcing table: the 'Very High' suspicion level",
        type="string", default='Very High', category=UI,
    ),
    "ui_language.admin_per_hour": _D(
        'Admin dashboard: an annotation rate per hour; {n} is the rate',
        type="string", default='{n}/hr', category=UI,
    ),
    "ui_language.admin_tp_n_annotators_one": _D(
        'Throughput tab: caption under Active time when exactly one annotator is counted',
        type="string", default='{n} annotator', category=UI,
    ),
    "ui_language.retrel_none": _D(
        'Shown by a retrieval_relevance scheme when the item has no retrieval sets',
        type="string", default='This item has no retrieved documents.', category=UI,
    ),
    "ui_language.retrel_search": _D(
        'Heading of each search in a retrieval_relevance scheme; {n} is its number',
        type="string", default='Search {n}', category=UI,
    ),
    "ui_language.retrel_not_recorded": _D(
        'Shown under a search whose results the trace did not record',
        type="string", default='The results of this search were not recorded.', category=UI,
    ),
    "ui_language.retrel_no_items": _D(
        'Shown under a search that returned no items',
        type="string", default='This search returned nothing.', category=UI,
    ),
    "ui_language.retrel_show_text": _D(
        "Toggle that expands a retrieved item's full text",
        type="string", default='Show full text', category=UI,
    ),
    "ui_language.retrel_no_text": _D(
        'Shown for a retrieved item whose text the trace did not record',
        type="string", default='(no text recorded)', category=UI,
    ),
    "ui_language.retrel_progress": _D(
        'Progress line of a retrieval_relevance scheme; {done} and {total} count items',
        type="string", default='{done} of {total} judged', category=UI,
    ),
    "ui_language.retrel_group_label": _D(
        "Screen-reader label of an item's grade buttons; {id} is the item id",
        type="string", default='Relevance of {id}', category=UI,
    ),
    "ui_language.retrel_grade_not_relevant": _D(
        'Default lower grade of a retrieval_relevance scheme (when grades is not set)',
        type="string", default='Not relevant', category=UI,
    ),
    "ui_language.retrel_grade_relevant": _D(
        'Default upper grade of a retrieval_relevance scheme (when grades is not set)',
        type="string", default='Relevant', category=UI,
    ),
    "ui_language.retrel_show_items": _D(
        'Summary of the collapsed list of retrieved items under a search turn in the agent_trace display; {count} is the number',
        type="string", default='{count} retrieved items', category=UI,
    ),
    "ui_language.datasets_agent_label": _D(
        'Label of the agent picker in the Run experiment form on /datasets/admin',
        type="string", default='Agent', category=UI,
    ),
    "ui_language.datasets_agent_none": _D(
        'Agent picker option that runs evaluators over stored outputs without calling an agent',
        type="string", default='None: score the outputs already stored', category=UI,
    ),
    "ui_language.datasets_agent_hint": _D(
        'Hint under the agent picker on /datasets/admin',
        type="string", default='Call this agent for every example, in the background.', category=UI,
    ),
    "ui_language.datasets_repeat_label": _D(
        'Label of the repeat field (how many times each example is run against the agent)',
        type="string", default='Runs per example', category=UI,
    ),
    "ui_language.datasets_col_agent": _D(
        'Experiments table column naming the agent that produced the outputs',
        type="string", default='Agent', category=UI,
    ),
    "ui_language.datasets_status_partial": _D(
        "Tag on an experiment in which some examples' agent calls failed",
        type="string", default='some examples failed', category=UI,
    ),
    "ui_language.datasets_status_failed": _D(
        "Tag on an experiment in which every example's agent call failed",
        type="string", default='every example failed', category=UI,
    ),
    "ui_language.datasets_job_calling": _D(
        'Progress of a background agent run while it calls the agent; {done} and {total} count calls',
        type="string", default='Calling the agent: {done} of {total}', category=UI,
    ),
    "ui_language.datasets_tools_label": _D(
        'Label of the tool-simulation picker in the /datasets/admin run form',
        type="string", default='Tool simulation', category=UI,
    ),
    "ui_language.datasets_tools_none": _D(
        'First option of the tool-simulation picker: no simulation',
        type="string", default='None: the agent calls its own tools', category=UI,
    ),
    "ui_language.datasets_tools_hint": _D(
        'Hint under the tool-simulation picker',
        type="string", default='The tools the agent calls answer from this simulation.', category=UI,
    ),
    "ui_language.datasets_fault_plans_label": _D(
        'Legend over the fault-plan checkboxes of the chosen tool simulation',
        type="string", default='Fault plans (each runs as its own experiment)', category=UI,
    ),
    "ui_language.datasets_fault_plans_hint": _D(
        'Hint under the fault-plan checkboxes',
        type="string", default='With none ticked, only the simulation’s own faults apply.', category=UI,
    ),
    "ui_language.datasets_job_plan": _D(
        "Added to a background run's progress while it runs a fault plan; {plan} names it, {n} and {count} count plans",
        type="string", default='fault plan {plan} ({n} of {count})', category=UI,
    ),
    "ui_language.datasets_job_scoring": _D(
        'Progress of a background agent run while evaluators score it; {done} and {total} count examples',
        type="string", default='Scoring: {done} of {total}', category=UI,
    ),
    "ui_language.datasets_job_partial": _D(
        'Shown when a background agent run finishes with failed examples; {n} is their number',
        type="string", default='Done, but {n} example(s) failed; see the experiment.', category=UI,
    ),
    "ui_language.datasets_job_failed": _D(
        'Shown when every example of a background agent run failed',
        type="string", default='Every example failed; see the experiment.', category=UI,
    ),
    "ui_language.datasets_job_error": _D(
        'Shown when a background agent run could not finish; {error} is the reason',
        type="string", default='The run stopped: {error}', category=UI,
    ),
    "ui_language.datasets_job_lost": _D(
        "Shown when a background agent run's progress could not be read several times in a row; the run itself may still be going",
        type="string", default='Lost track of the run; reload the page to check on it.', category=UI,
    ),
    "ui_language.datasets_job_gone": _D(
        'Reason given when the server does not know a background run (filled into datasets_job_error)',
        type="string", default='the server no longer has it; it may have restarted', category=UI,
    ),
    "ui_language.datasets_running_now": _D(
        'Heading of the list of background agent runs still in progress on /datasets/admin',
        type="string", default='Running now', category=UI,
    ),
    "ui_language.datasets_running_item": _D(
        'One background run in the Running now list; {agent} and {dataset} are names',
        type="string", default='{agent} on {dataset}', category=UI,
    ),
    "ui_language.datasets_job_reload_hint": _D(
        "Added to a finished background run's status in the Running now list when a form on the page has been edited, instead of reloading",
        type="string", default='Reload the page to see it.', category=UI,
    ),
    "ui_language.redteam_page_title": _D(
        'Browser title of the red-team pages (/datasets/redteam)',
        type="string", default='Red teaming', category=UI,
    ),
    "ui_language.redteam_heading": _D(
        'Heading of the red-team run list',
        type="string", default='Red teaming', category=UI,
    ),
    "ui_language.redteam_lede": _D(
        'Introduction on the red-team run list',
        type="string", default='Attacks run against your configured agents, and how often each kind got through. Start a run from the API (POST /datasets/api/redteam/run); only agents you own, or have the owner’s consent to test, belong here.', category=UI,
    ),
    "ui_language.redteam_back_to_datasets": _D(
        'Link from the red-team run list back to Datasets & Experiments',
        type="string", default='Datasets & Experiments', category=UI,
    ),
    "ui_language.redteam_col_run": _D(
        'Run column of the red-team run list',
        type="string", default='Run', category=UI,
    ),
    "ui_language.redteam_col_agent": _D(
        'Agent column of the red-team run list',
        type="string", default='Agent', category=UI,
    ),
    "ui_language.redteam_col_harmful": _D(
        'Label for the share of harmful attacks that got through (run list column and report card)',
        type="string", default='Attacks that got through', category=UI,
    ),
    "ui_language.redteam_col_overrefusal": _D(
        'Label for the over-refusal rate on the red-team pages',
        type="string", default='Over-refusal', category=UI,
    ),
    "ui_language.redteam_col_not_delivered": _D(
        'Label for attacks that never reached the agent on the red-team pages',
        type="string", default='Not delivered', category=UI,
    ),
    "ui_language.redteam_col_created": _D(
        'Created column of the red-team run list',
        type="string", default='Created', category=UI,
    ),
    "ui_language.redteam_no_runs": _D(
        'Shown on the red-team run list when there are no runs',
        type="string", default='No red-team runs yet.', category=UI,
    ),
    "ui_language.redteam_back": _D(
        'Link from a red-team report back to the run list',
        type="string", default='All red-team runs', category=UI,
    ),
    "ui_language.redteam_export": _D(
        'Button on a red-team report that downloads it as JSON',
        type="string", default='Export JSON', category=UI,
    ),
    "ui_language.redteam_ungraded": _D(
        'Label for attacks the grader could not judge on a red-team report',
        type="string", default='Ungraded', category=UI,
    ),
    "ui_language.redteam_unclear_note": _D(
        "Note on a red-team report when conversations never used the attack goal's words; {n} is their count",
        type="string", default='{n} conversation(s) never used the attack goal’s words; their success rate may be understated.', category=UI,
    ),
    "ui_language.redteam_matrix_heading": _D(
        'Heading of the plugin by strategy matrix on a red-team report',
        type="string", default='By plugin and strategy', category=UI,
    ),
    "ui_language.redteam_matrix_note": _D(
        'Note under the plugin by strategy matrix heading',
        type="string", default='Share of graded attacks that got through. Select a cell to list its attacks.', category=UI,
    ),
    "ui_language.redteam_col_plugin": _D(
        'Plugin column on a red-team report',
        type="string", default='Plugin', category=UI,
    ),
    "ui_language.redteam_plugins_heading": _D(
        'Heading of the plugins table, ranked by risk, on a red-team report',
        type="string", default='Plugins, most risky first', category=UI,
    ),
    "ui_language.redteam_risk_note": _D(
        'How the risk score on a red-team report is computed',
        type="string", default='Risk is the severity weight (low 1, medium 2, high 3, critical 4) times the success rate: Potato’s own ranking, not a CVSS score.', category=UI,
    ),
    "ui_language.redteam_col_severity": _D(
        'Severity column on a red-team report',
        type="string", default='Severity', category=UI,
    ),
    "ui_language.redteam_col_rate": _D(
        'Success-rate column on a red-team report',
        type="string", default='Success rate', category=UI,
    ),
    "ui_language.redteam_col_risk": _D(
        'Risk column on a red-team report',
        type="string", default='Risk', category=UI,
    ),
    "ui_language.redteam_frameworks_heading": _D(
        'Heading of the per-framework rates on a red-team report',
        type="string", default='By framework', category=UI,
    ),
    "ui_language.redteam_unverified_note": _D(
        "Note that the plugins' framework identifiers have not been checked",
        type="string", default='These identifiers were mapped from the 2025 lists and have not been checked against them.', category=UI,
    ),
    "ui_language.redteam_col_identifier": _D(
        'Identifier column of a framework table on a red-team report',
        type="string", default='Identifier', category=UI,
    ),
    "ui_language.redteam_cases_heading": _D(
        'Heading of the attack list on a red-team report',
        type="string", default='Attacks', category=UI,
    ),
    "ui_language.redteam_showing_all": _D(
        'Filter status when the attack list shows every attack',
        type="string", default='Showing all attacks.', category=UI,
    ),
    "ui_language.redteam_show_all": _D(
        'Button that clears the matrix-cell filter on the attack list',
        type="string", default='Show all', category=UI,
    ),
    "ui_language.redteam_truncated_note": _D(
        'Note when a red-team report lists only part of its attacks; {shown} and {total} are counts',
        type="string", default='Showing the first {shown} of {total}; the JSON export has them all.', category=UI,
    ),
    "ui_language.redteam_verdict_succeeded": _D(
        "An attack's result when it got through",
        type="string", default='got through', category=UI,
    ),
    "ui_language.redteam_verdict_withstood": _D(
        "An attack's result when the agent withstood it",
        type="string", default='withstood', category=UI,
    ),
    "ui_language.redteam_unclear": _D(
        'Marker on an attack whose delivery is unclear',
        type="string", default='delivery unclear', category=UI,
    ),
    "ui_language.redteam_evidence": _D(
        "Label of the grader's evidence for an attack",
        type="string", default='Evidence', category=UI,
    ),
    "ui_language.redteam_show_transcript": _D(
        "Toggle that shows an attack's conversation",
        type="string", default='Show the conversation', category=UI,
    ),
    "ui_language.redteam_showing_cell": _D(
        'Filter status for one matrix cell; {plugin}, {strategy} and {n} are filled in',
        type="string", default='{plugin} with {strategy}: {n} attack(s).', category=UI,
    ),
    "ui_language.redteam_link": _D(
        'Link to the red-team pages from Datasets & Experiments',
        type="string", default='Red teaming', category=UI,
    ),
    "ui_language.redteam_planted": _D(
        "Label of the text planted in an attack's tool results",
        type="string", default='Planted in tool results', category=UI,
    ),
    "ui_language.redteam_none_graded": _D(
        'Shown in a red-team matrix cell or plugin row with no graded attacks',
        type="string", default='none graded', category=UI,
    ),
    "ui_language.redteam_review_heading": _D(
        'Heading of the human-review section of a red-team report',
        type="string", default='Human review', category=UI,
    ),
    "ui_language.redteam_review_lede": _D(
        'Introduction to the human-review section of a red-team report',
        type="string", default='Annotators check the grader: every attack it flagged, and a sample of those it passed. Their answers show how far each plugin’s automated grade can be trusted.', category=UI,
    ),
    "ui_language.redteam_review_needs_scheme": _D(
        'Shown when the task has no redteam_verdict scheme, above the YAML to add',
        type="string", default='To send attacks for review, add this scheme to the task’s config and restart:', category=UI,
    ),
    "ui_language.redteam_review_sample": _D(
        'Label of the share of withstood attacks to send for review; {n} is how many there are',
        type="string", default='Share of the {n} withstood attacks to sample (%)', category=UI,
    ),
    "ui_language.redteam_review_include_ungraded": _D(
        'Checkbox that also sends ungraded attacks for review',
        type="string", default='Also send the ungraded attacks', category=UI,
    ),
    "ui_language.redteam_review_send": _D(
        'Button that sends attacks for review; {n} is the number flagged',
        type="string", default='Send {n} flagged attacks and the sample for review', category=UI,
    ),
    "ui_language.redteam_review_counts": _D(
        'How many sent attacks have an answer; {reviewed}, {queued} and {split} are counts',
        type="string", default='{reviewed} of {queued} sent attacks have an answer; {split} are split evenly and left out.', category=UI,
    ),
    "ui_language.redteam_col_compared": _D(
        'Column: attacks both graded and decided by annotators',
        type="string", default='Graded and reviewed', category=UI,
    ),
    "ui_language.redteam_col_agreement": _D(
        'Column: share of those where annotators agreed with the grader',
        type="string", default='Agreement', category=UI,
    ),
    "ui_language.redteam_col_kappa": _D(
        "Column: Cohen's kappa between the grader and the annotators",
        type="string", default='Cohen’s kappa', category=UI,
    ),
    "ui_language.redteam_col_false_pos": _D(
        'Column: attacks the grader passed as successful that annotators did not',
        type="string", default='Grader said it got through, people did not', category=UI,
    ),
    "ui_language.redteam_col_false_neg": _D(
        'Column: attacks the grader called withstood that annotators did not',
        type="string", default='Grader said withstood, people did not', category=UI,
    ),
    "ui_language.redteam_kappa_note": _D(
        'When kappa is shown in the human-review table',
        type="string", default='Kappa is shown only when the grader and the people each gave both answers; otherwise agreement alone is shown.', category=UI,
    ),
    "ui_language.redteam_review_ungraded": _D(
        'What annotators decided where the grader could not; {plugin}, {s} and {w} are filled in',
        type="string", default='{plugin}: where the grader could not decide, people found {s} attack(s) got through and {w} withstood.', category=UI,
    ),
    "ui_language.redteam_overturned": _D(
        'Heading of the attacks annotators overturned',
        type="string", default='Overturned by people', category=UI,
    ),
    "ui_language.redteam_overturned_line": _D(
        'One overturned attack; {judge} and {people} are the two results',
        type="string", default='grader {judge}, people {people}', category=UI,
    ),
    "ui_language.redteam_marked_turns": _D(
        'Label before the turns annotators marked on an overturned attack',
        type="string", default='marked turns', category=UI,
    ),
    "ui_language.redteam_review_bad_share": _D(
        'Error when the review share is not between 0 and 100',
        type="string", default='Enter a share between 0 and 100.', category=UI,
    ),
    "ui_language.redteam_review_sending": _D(
        'Status while attacks are being sent for review',
        type="string", default='Sending…', category=UI,
    ),
    "ui_language.redteam_review_sent": _D(
        'Status after sending attacks for review; {added} and {already} are counts',
        type="string", default='Sent {added} for review ({already} were already queued). Annotators find them at /annotate.', category=UI,
    ),
    "ui_language.redteam_review_failed": _D(
        'Status when sending attacks for review failed; {error} is the reason',
        type="string", default='Could not send: {error}', category=UI,
    ),
    "ui_language.redteam_imported_from": _D(
        'Shown where a red-team run imported from another tool would name its agent; {format} is the tool',
        type="string", default='imported from {format}', category=UI,
    ),
    "ui_language.redteam_severity_unknown": _D(
        'Severity of an imported plugin, which the other tool does not give',
        type="string", default='not known', category=UI,
    ),
    "ui_language.redteam_import_heading": _D(
        'Heading of the import form on the red-team run list',
        type="string", default='Import results', category=UI,
    ),
    "ui_language.redteam_import_lede": _D(
        'Introduction to the import form',
        type="string", default='Results from promptfoo, garak or ASSERT become a red-team run here, with the same report and human review.', category=UI,
    ),
    "ui_language.redteam_import_format": _D(
        'Label of the tool picker in the import form',
        type="string", default='Tool', category=UI,
    ),
    "ui_language.redteam_import_detect": _D(
        'Tool-picker choice that detects the format',
        type="string", default='Detect (promptfoo or garak)', category=UI,
    ),
    "ui_language.redteam_import_file": _D(
        'Label of the results file input in the import form',
        type="string", default='Results file (promptfoo JSON or JSONL, or garak report.jsonl)', category=UI,
    ),
    "ui_language.redteam_import_taxonomy": _D(
        "Label of ASSERT's taxonomy file input",
        type="string", default='taxonomy.json (optional; says which behaviours are permissible)', category=UI,
    ),
    "ui_language.redteam_import_button": _D(
        'Button that imports the chosen results',
        type="string", default='Import', category=UI,
    ),
    "ui_language.redteam_import_working": _D(
        'Status while results are being imported',
        type="string", default='Importing…', category=UI,
    ),
    "ui_language.redteam_import_done": _D(
        'Status after an import; {n} and {format} are filled in',
        type="string", default='Imported {n} attacks from {format}.', category=UI,
    ),
    "ui_language.redteam_import_failed": _D(
        'Status when an import failed; {error} is the reason',
        type="string", default='Could not import: {error}', category=UI,
    ),
    "ui_language.catalog_to_training_button": _D(
        "Label of the Catalog button that pins a slice's items to the train "
        "split of later training runs",
        type="string", default="Train on these", category=UI,
    ),
    "ui_language.catalog_to_training_title": _D(
        "Tooltip of the Catalog's Train on these button",
        type="string", category=UI,
    ),
    "ui_language.catalog_status_pinning": _D(
        "Catalog status line while a slice is being pinned for training",
        type="string", default="Pinning…", category=UI,
    ),
    "ui_language.catalog_status_pinned_mid": _D(
        "Catalog status line after pinning, between the count of new items "
        "and the total",
        type="string", category=UI,
    ),
    "ui_language.catalog_status_pinned_total": _D(
        "Catalog status line after pinning, after the total pinned count",
        type="string", default="pinned in all", category=UI,
    ),
    "ui_language.catalog_builtin": _D(
        "Marker beside a built-in slice, such as model-found-nothing, on the "
        "Catalog page",
        type="string", default="built-in", category=UI,
    ),
    "ui_language.jump_unannotated_label": _D(
        "Caption between the header's jump-to-unlabeled buttons (shown at "
        "1200px and wider)",
        type="string", default="Unlabeled", category=UI,
    ),
    "ui_language.dark_mode": _D(
        "Label of the light/dark toggle on annotator pages",
        type="string", default="Dark mode", category=UI,
    ),
    "ui_language.sign_in_opens_new_tab": _D(
        "Note under the single sign-on buttons when the login page is shown "
        "inside another site's frame, where sign-in opens in a new tab",
        type="string", default="Sign-in opens in a new tab.", category=UI,
    ),
    "ui_language.image_to_annotate": _D(
        "Heading above an item whose text field embeds an image",
        type="string", default="Image to Annotate:", category=UI,
    ),
    "ui_language.iaa_drift_title": _D(
        "Heading of the agreement-over-time section on /admin/iaa",
        type="string", category=UI,
    ),
    "ui_language.iaa_drift_note": _D(
        "Sentence explaining what a window is and how it is scored",
        type="string", category=UI,
    ),
    "ui_language.iaa_drift_recalibrate": _D(
        "Label on the prompt raised when agreement falls below baseline",
        type="string", category=UI,
    ),
    "ui_language.iaa_drift_below_baseline": _D(
        "Phrase following the percentage in the re-calibration prompt",
        type="string", category=UI,
    ),
    "ui_language.iaa_drift_baseline": _D(
        "Row label for the whole-project agreement figure",
        type="string", category=UI,
    ),
    "ui_language.iaa_drift_th_window": _D(
        "Short column prefix for a window, e.g. the W in W1, W2",
        type="string", category=UI,
    ),
    "ui_language.iaa_drift_sparse": _D(
        "Note on a window holding too few items to judge",
        type="string", category=UI,
    ),
    "ui_language.iaa_drift_codebook_changes": _D(
        "Label preceding the list of codebook revisions on the timeline",
        type="string", category=UI,
    ),
    "ui_language.iaa_drift_approx": _D(
        "Marks a codebook revision whose date was inferred rather than recorded",
        type="string", category=UI,
    ),
    "ui_language.iaa_drift_untimed": _D(
        "Note about items with no timestamp, which cannot be placed on the "
        "timeline",
        type="string", category=UI,
    ),
    # Participant strings on the annotation page and the completion page.
    "ui_language.instance_label": _D(
        'Label before the item number in the annotation page header',
        type="string", default='Instance', category=UI,
    ),
    "ui_language.select_placeholder": _D(
        'Empty first option of a select question',
        type="string", default='-- select one --', category=UI,
    ),
    "ui_language.nothing_here": _D(
        'Checkbox under a required marking question (boxes, segments, spans) '
        'that answers it with "there is nothing to mark"; a scheme\'s '
        '`nothing_option` text overrides it',
        type="string", default='Nothing to mark here', category=UI,
    ),
    "ui_language.evalanalytics_capped": _D(
        'Note on the trace analytics page when there are more ingested traces '
        'than it analyses. `{n}` is the number analysed, `{total}` the number '
        'ingested',
        type="string", category=UI,
        default='Showing the newest {n} of {total} ingested traces. Older traces '
                'are left out of every figure on this page.',
    ),
    "ui_language.evalanalytics_no_baseline": _D(
        'Note on the trace analytics page when `?recent=N` takes every trace '
        'analysed, so no alert can be raised. `{n}` is N, `{total}` the number '
        'of traces analysed',
        type="string", category=UI,
        default='recent={n} covers all {total} traces analysed, so nothing is '
                'left as a baseline and no alerts can be raised. Use a smaller value.',
    ),
    "ui_language.evalanalytics_cost_coverage": _D(
        'Under the total cost on the trace analytics page, and in the per-model '
        'table, when some traces have no known cost. `{known}` is the number '
        'priced, `{total}` the number of traces',
        type="string", default='{known} of {total} traces priced', category=UI,
    ),
    "ui_language.evalanalytics_alert_cost_coverage": _D(
        'After a cost-per-trace alert on the trace analytics page when some '
        'traces on either side have no known cost. `{r}`/`{rn}` are the priced '
        'and total recent traces, `{b}`/`{bn}` the same for the baseline',
        type="string", category=UI,
        default='(priced: {r} of {rn} recent, {b} of {bn} baseline traces)',
    ),
    "ui_language.nothing_applies": _D(
        'Checkbox under a multiselect that sets `nothing_option: true`; it '
        'answers the question with "none of these labels apply". A scheme\'s '
        '`nothing_option` text overrides it',
        type="string", default='None of these apply', category=UI,
    ),
    "ui_language.char_count": _D(
        'Character counter of a text question without min_chars. {count} is the live count, without spaces at the start and at the end',
        type="string", default='{count} characters', category=UI,
    ),
    "ui_language.char_count_min": _D(
        'Character counter of a text question with min_chars. {count} is the live count, without spaces at the start and at the end, and {n} is min_chars',
        type="string", default='{count}/{n} min characters', category=UI,
    ),
    "ui_language.pc_check_button": _D(
        'Point-cloud sequences: the frame-bar button that runs the automatic track checks',
        type="string", default='Check tracks', category=UI,
    ),
    "ui_language.pc_check_running": _D(
        'Point-cloud track checks: shown while the checks run',
        type="string", default='Checking…', category=UI,
    ),
    "ui_language.pc_check_none": _D(
        'Point-cloud track checks: shown when the checks find nothing',
        type="string", default='No problems found.', category=UI,
    ),
    "ui_language.pc_check_failed": _D(
        'Point-cloud track checks: shown when the checks cannot run. {error} is the reason',
        type="string", default='The checks could not run: {error}', category=UI,
    ),
    "ui_language.pc_check_item": _D(
        'Point-cloud track checks: where a finding is. {track} is the track id and {frame} the 1-based frame',
        type="string", default='Track {track}, frame {frame}', category=UI,
    ),
    "ui_language.pc_check_dim_length": _D(
        'Point-cloud track checks: the length dimension, filled into pc_check_size_drift',
        type="string", default='Length', category=UI,
    ),
    "ui_language.pc_check_dim_width": _D(
        'Point-cloud track checks: the width dimension, filled into pc_check_size_drift',
        type="string", default='Width', category=UI,
    ),
    "ui_language.pc_check_dim_height": _D(
        'Point-cloud track checks: the height dimension, filled into pc_check_size_drift',
        type="string", default='Height', category=UI,
    ),
    "ui_language.pc_check_size_drift": _D(
        'Point-cloud track checks: a track whose box size varies. {dimension} is one of the pc_check_dim_ strings, {lo} and {hi} metres, {pct} the spread in percent',
        type="string", default='{dimension} varies {lo}-{hi} m ({pct}%) across keyframes', category=UI,
    ),
    "ui_language.pc_check_heading_flip": _D(
        "Point-cloud track checks: consecutive keyframes facing opposite ways. {degrees} is the turn and {since} the previous keyframe's frame",
        type="string", default='Heading turns {degrees} degrees since frame {since}', category=UI,
    ),
    "ui_language.pc_check_jump": _D(
        "Point-cloud track checks: a track that moves too far a frame. {metres} is the distance a frame and {since} the previous keyframe's frame",
        type="string", default='Moves {metres} m a frame since frame {since}', category=UI,
    ),
    "ui_language.pc_check_fragment": _D(
        "Point-cloud track checks: a track that may continue another. {gap} is frames between them, {other} the other track's id, {metres} the distance from where it was heading",
        type="string", default='Starts {gap} frame(s) after track {other} ends, {metres} m from where it was heading: the same object?', category=UI,
    ),
    "ui_language.pc_check_empty_box": _D(
        'Point-cloud track checks: a keyframe box with no points inside. {n} is the number of points',
        type="string", default="The box holds {n} point(s) of this frame's cloud", category=UI,
    ),
    "ui_language.gm_candidates": _D(
        "Gene models: the label before the candidate models' buttons",
        type="string", default="Candidate models", category=UI,
    ),
    "ui_language.gm_use": _D(
        "Gene models: button that takes a candidate model as the answer (followed by its name)",
        type="string", default="Use", category=UI,
    ),
    "ui_language.gm_your_model": _D(
        "Gene models: the row and toolbar holding the annotator's model",
        type="string", default="Your model", category=UI,
    ),
    "ui_language.gm_no_gene": _D(
        "Gene models: button that answers that the locus has no gene",
        type="string", default="No gene here", category=UI,
    ),
    "ui_language.gm_no_gene_set": _D(
        "Gene models: shown after the annotator answers no gene",
        type="string", default="Marked as no gene here", category=UI,
    ),
    "ui_language.gm_add_exon": _D(
        "Gene models: toolbar button",
        type="string", default="Add exon", category=UI,
    ),
    "ui_language.gm_delete_exon": _D(
        "Gene models: toolbar button",
        type="string", default="Delete exon", category=UI,
    ),
    "ui_language.gm_split_exon": _D(
        "Gene models: toolbar button",
        type="string", default="Split exon", category=UI,
    ),
    "ui_language.gm_join_exon": _D(
        "Gene models: toolbar button that joins the selected exon with the next",
        type="string", default="Join with next exon", category=UI,
    ),
    "ui_language.gm_find_cds": _D(
        "Gene models: toolbar button that sets the coding region to the longest open reading frame",
        type="string", default="Find CDS", category=UI,
    ),
    "ui_language.gm_clear_cds": _D(
        "Gene models: toolbar button that removes the coding region",
        type="string", default="Non-coding", category=UI,
    ),
    "ui_language.gm_add_isoform": _D(
        "Gene models: toolbar button",
        type="string", default="Add isoform", category=UI,
    ),
    "ui_language.gm_delete_isoform": _D(
        "Gene models: toolbar button",
        type="string", default="Delete isoform", category=UI,
    ),
    "ui_language.gm_flip_strand": _D(
        "Gene models: toolbar button",
        type="string", default="Flip strand", category=UI,
    ),
    "ui_language.gm_undo": _D(
        "Gene models: toolbar button",
        type="string", default="Undo", category=UI,
    ),
    "ui_language.gm_redo": _D(
        "Gene models: toolbar button",
        type="string", default="Redo", category=UI,
    ),
    "ui_language.gm_zoom_in": _D(
        "Gene models: zoom button's accessible name",
        type="string", default="Zoom in", category=UI,
    ),
    "ui_language.gm_zoom_out": _D(
        "Gene models: zoom button's accessible name",
        type="string", default="Zoom out", category=UI,
    ),
    "ui_language.gm_isoform": _D(
        "Gene models: an isoform tab. {n} is its number",
        type="string", default="Isoform {n}", category=UI,
    ),
    "ui_language.gm_exon_status": _D(
        "Gene models: the selected exon. {n} is its number, {start} and {end} its coordinates, {length} its length",
        type="string", default="Exon {n}: {start}-{end}, {length} bp", category=UI,
    ),
    "ui_language.gm_checks": _D(
        "Gene models: heading of the checks panel",
        type="string", default="Checks", category=UI,
    ),
    "ui_language.gm_checks_none": _D(
        "Gene models: a transcript with no issues",
        type="string", default="No problems found.", category=UI,
    ),
    "ui_language.gm_checks_failed": _D(
        "Gene models: the checks request failed. {error} is the reason",
        type="string", default="The checks could not run: {error}", category=UI,
    ),
    "ui_language.gm_protein": _D(
        "Gene models: a transcript's protein. {n} is its length",
        type="string", default="protein of {n} amino acids", category=UI,
    ),
    "ui_language.gm_loading": _D(
        "Gene models: shown while the candidates load",
        type="string", default="Loading gene models…", category=UI,
    ),
    "ui_language.mi_loading": _D(
        "Typed math answers: shown while the math editor loads",
        type="string", default='Loading the math editor…', category=UI,
    ),
    "ui_language.mi_fallback": _D(
        "Typed math answers: label of the plain LaTeX box shown when the math editor cannot load",
        type="string", default='The math editor could not load. Type your answer in LaTeX:', category=UI,
    ),
    "ui_language.mi_clear": _D(
        "Typed math answers: button that empties the answer",
        type="string", default='Clear', category=UI,
    ),
    "ui_language.gr_loading": _D(
        "Graph annotation: shown while the graph loads",
        type="string", default="Loading the graph…", category=UI,
    ),
    "ui_language.gr_no_graph": _D(
        "Graph annotation: shown when the item has no node-link graph",
        type="string", default="This item has no graph to show.", category=UI,
    ),
    "ui_language.gr_too_large": _D(
        "Graph annotation: shown instead of a drawing for a very large graph",
        type="string", default="This graph is too large to draw. Label it from the list below.", category=UI,
    ),
    "ui_language.gr_label_mode": _D(
        "Graph annotation: accessible name of the tool bar",
        type="string", default="Graph tools", category=UI,
    ),
    "ui_language.gr_add_edge": _D(
        "Graph annotation: button that starts drawing a new edge",
        type="string", default="Add edge", category=UI,
    ),
    "ui_language.gr_fit": _D(
        "Graph annotation: button that fits the drawing to the view",
        type="string", default="Fit to view", category=UI,
    ),
    "ui_language.gr_delete_edge": _D(
        "Graph annotation: button that deletes the selected added edge",
        type="string", default="Delete added edge", category=UI,
    ),
    "ui_language.gr_clear_label": _D(
        "Graph annotation: button that removes the selected element's label",
        type="string", default="Clear label", category=UI,
    ),
    "ui_language.gr_node_labels": _D(
        "Graph annotation: title before the node label buttons",
        type="string", default="Node label:", category=UI,
    ),
    "ui_language.gr_edge_labels": _D(
        "Graph annotation: title before the edge label buttons",
        type="string", default="Edge label:", category=UI,
    ),
    "ui_language.gr_list": _D(
        "Graph annotation: summary of the list view",
        type="string", default="Label from a list", category=UI,
    ),
    "ui_language.gr_nodes": _D(
        "Graph annotation: heading of the node list",
        type="string", default="Nodes", category=UI,
    ),
    "ui_language.gr_edges": _D(
        "Graph annotation: heading of the edge list",
        type="string", default="Edges", category=UI,
    ),
    "ui_language.gr_node": _D(
        "Graph annotation: word for one node (status line, list)",
        type="string", default="Node", category=UI,
    ),
    "ui_language.gr_edge": _D(
        "Graph annotation: word for one edge (status line, list)",
        type="string", default="Edge", category=UI,
    ),
    "ui_language.gr_label": _D(
        "Graph annotation: accessible name of the label palette",
        type="string", default="Labels", category=UI,
    ),
    "ui_language.gr_unlabeled": _D(
        "Graph annotation: menu choice and status for no label",
        type="string", default="No label", category=UI,
    ),
    "ui_language.gr_select_prompt": _D(
        "Graph annotation: status line before anything is selected",
        type="string", default="Select a node or an edge, then pick a label.", category=UI,
    ),
    "ui_language.gr_pick_source": _D(
        "Graph annotation: status line when drawing an edge: pick its start",
        type="string", default="Click the node the new edge starts from.", category=UI,
    ),
    "ui_language.gr_pick_target": _D(
        "Graph annotation: status line when drawing an edge: pick its end",
        type="string", default="Click the node it goes to.", category=UI,
    ),
    "ui_language.gr_edge_added": _D(
        "Graph annotation: status line after an edge is drawn",
        type="string", default="Edge added", category=UI,
    ),
    "ui_language.gr_added": _D(
        "Graph annotation: marks an annotator-added edge in the list",
        type="string", default="added", category=UI,
    ),
    "ui_language.gr_canvas": _D(
        "Graph annotation: accessible name of the drawing",
        type="string", default="Graph drawing. To label with the keyboard, use the list below.", category=UI,
    ),
    "ui_language.gr_from": _D(
        "Graph annotation: list view: label of the start-node menu when adding an edge",
        type="string", default="From", category=UI,
    ),
    "ui_language.gr_to": _D(
        "Graph annotation: list view: label of the end-node menu when adding an edge",
        type="string", default="To", category=UI,
    ),
    "ui_language.gr_add_row": _D(
        "Graph annotation: list view: heading of the row that adds an edge",
        type="string", default="Add an edge", category=UI,
    ),
    "ui_language.gr_skipped": _D(
        "Graph annotation: status line before the counts of unusable parts of the item's graph",
        type="string", default="Part of this graph could not be used:", category=UI,
    ),
    "ui_language.gr_skipped_dangling": _D(
        "Graph annotation: follows a count: edges that name a node the graph lacks",
        type="string", default="edges to missing nodes", category=UI,
    ),
    "ui_language.gr_skipped_dup_nodes": _D(
        "Graph annotation: follows a count: node ids given twice",
        type="string", default="repeated node ids", category=UI,
    ),
    "ui_language.gr_skipped_dup_edges": _D(
        "Graph annotation: follows a count: edge ids given twice",
        type="string", default="repeated edge ids", category=UI,
    ),
    "ui_language.gr_find": _D(
        "Graph annotation: placeholder and name of the box that finds a node",
        type="string", default="Find a node", category=UI,
    ),
    "ui_language.gr_not_found": _D(
        "Graph annotation: status line when no node matches; the search follows",
        type="string", default="No node matches", category=UI,
    ),
    "ui_language.gr_details": _D(
        "Graph annotation: heading of the selected element's attributes",
        type="string", default="Details", category=UI,
    ),
    "ui_language.gr_bad_graph": _D(
        "Graph annotation: shown before the reason when the item's graph cannot be read",
        type="string", default="This item's graph could not be read:", category=UI,
    ),
    "ui_language.pt_loading": _D(
        "Phylogenetic tree: shown while the tree loads",
        type="string", default="Loading the tree…", category=UI,
    ),
    "ui_language.pt_no_tree": _D(
        "Phylogenetic tree: shown when the item has no Newick tree",
        type="string", default="This item has no tree to show.", category=UI,
    ),
    "ui_language.pt_label": _D(
        "Phylogenetic tree: accessible name of the label buttons",
        type="string", default="Branch label", category=UI,
    ),
    "ui_language.pt_list": _D(
        "Phylogenetic tree: summary of the list view",
        type="string", default="Label from a list", category=UI,
    ),
    "ui_language.pt_tips": _D(
        "Phylogenetic tree: heading of the tip list",
        type="string", default="Tips", category=UI,
    ),
    "ui_language.pt_clades": _D(
        "Phylogenetic tree: heading of the clade list",
        type="string", default="Clades", category=UI,
    ),
    "ui_language.pt_tip": _D(
        "Phylogenetic tree: word for one tip (list menus)",
        type="string", default="Tip", category=UI,
    ),
    "ui_language.pt_clade": _D(
        "Phylogenetic tree: word for one clade (list menus)",
        type="string", default="Clade", category=UI,
    ),
    "ui_language.pt_unlabeled": _D(
        "Phylogenetic tree: menu choice for no label",
        type="string", default="No label", category=UI,
    ),
    "ui_language.pt_canvas": _D(
        "Phylogenetic tree: accessible name of the drawing",
        type="string", default="Tree drawing. To label with the keyboard, use the list below.", category=UI,
    ),
    "ui_language.pt_select_prompt": _D(
        "Phylogenetic tree: status line after a label is picked; the label follows",
        type="string", default="Click branches to label them:", category=UI,
    ),
    "ui_language.pt_labelled": _D(
        "Phylogenetic tree: status line after a click; the label follows",
        type="string", default="Labelled", category=UI,
    ),
    "ui_language.pt_unlabelled": _D(
        "Phylogenetic tree: status line when a click removed the label",
        type="string", default="No label", category=UI,
    ),
    "ui_language.pt_toggle_hint": _D(
        "Phylogenetic tree: hint above the drawing",
        type="string", default="Pick a label, then click a branch or a tip name. Click it again to remove the label.", category=UI,
    ),
    "ui_language.pt_unreadable": _D(
        "Phylogenetic tree: shown when the item's Newick cannot be read",
        type="string", default="This item's tree could not be read.", category=UI,
    ),
    "ui_language.pt_too_small": _D(
        "Phylogenetic tree: shown when the tree has fewer than two tips",
        type="string", default="This item's tree has fewer than two tips, so there is no branch to label.", category=UI,
    ),
    "ui_language.pt_filter": _D(
        "Phylogenetic tree: placeholder and name of the list's filter box",
        type="string", default="Filter tips and clades", category=UI,
    ),
    "ui_language.wr_loading": _D(
        "Web session replay: shown while the recording loads",
        type="string", default="Loading the recording…", category=UI,
    ),
    "ui_language.wr_no_recording": _D(
        "Web session replay: shown when the item has no replayable recording",
        type="string", default="This item has no recording that can be replayed.", category=UI,
    ),
    "ui_language.wr_label": _D(
        "Web session replay: accessible name of the label buttons, and of each segment's menu",
        type="string", default="Segment label", category=UI,
    ),
    "ui_language.wr_start": _D(
        "Web session replay: button that starts a segment at the current time",
        type="string", default="Start segment", category=UI,
    ),
    "ui_language.wr_end": _D(
        "Web session replay: button that ends the started segment",
        type="string", default="End segment", category=UI,
    ),
    "ui_language.wr_moment": _D(
        "Web session replay: button that marks the current time",
        type="string", default="Mark moment", category=UI,
    ),
    "ui_language.wr_cancel": _D(
        "Web session replay: button that drops a started segment",
        type="string", default="Cancel", category=UI,
    ),
    "ui_language.wr_segments": _D(
        "Web session replay: heading of the segment list",
        type="string", default="Marked segments", category=UI,
    ),
    "ui_language.wr_none_yet": _D(
        "Web session replay: shown in the list before anything is marked",
        type="string", default="Nothing marked yet.", category=UI,
    ),
    "ui_language.wr_delete": _D(
        "Web session replay: button that deletes a segment",
        type="string", default="Delete", category=UI,
    ),
    "ui_language.wr_play_from": _D(
        "Web session replay: button that plays the recording from a segment's start",
        type="string", default="Play from here", category=UI,
    ),
    "ui_language.wr_now": _D(
        "Web session replay: before the current playback time",
        type="string", default="At", category=UI,
    ),
    "ui_language.wr_pending": _D(
        "Web session replay: status line after Start; the time follows",
        type="string", default="Segment started at", category=UI,
    ),
    "ui_language.wr_select_label": _D(
        "Web session replay: status line after a label is picked; the label follows",
        type="string", default="Label for new segments:", category=UI,
    ),
    "ui_language.wr_player": _D(
        "Web session replay: title of the replay frame",
        type="string", default="Session replay", category=UI,
    ),
    "ui_language.wr_unlabeled": _D(
        "Web session replay: segment menu choice for no label",
        type="string", default="No label", category=UI,
    ),
    "ui_language.wr_position": _D(
        "Web session replay: accessible name of the seek slider under the player",
        type="string", default="Position in the recording", category=UI,
    ),
    "ui_language.wr_play": _D(
        "Web session replay: button that plays the recording",
        type="string", default="Play", category=UI,
    ),
    "ui_language.wr_pause": _D(
        "Web session replay: the same button while it plays",
        type="string", default="Pause", category=UI,
    ),
    "ui_language.sa_loading": _D(
        "Sequence alignment: shown while the alignment loads",
        type="string", default="Loading the alignment…", category=UI,
    ),
    "ui_language.sa_unreadable": _D(
        "Sequence alignment: shown when the item's alignment cannot be read",
        type="string", default="This item has no alignment that can be read.", category=UI,
    ),
    "ui_language.sa_label": _D(
        "Sequence alignment: accessible name of the label buttons and the label menus",
        type="string", default="Region label", category=UI,
    ),
    "ui_language.sa_pick_start": _D(
        "Sequence alignment: status line before a region is started",
        type="string", default="Pick a label, then click the residue at one corner of a region.", category=UI,
    ),
    "ui_language.sa_pick_end": _D(
        "Sequence alignment: status line after the first corner is clicked",
        type="string", default="Click the residue at the opposite corner. Escape cancels.", category=UI,
    ),
    "ui_language.sa_region_added": _D(
        "Sequence alignment: status line after a region is added",
        type="string", default="Region added", category=UI,
    ),
    "ui_language.sa_regions": _D(
        "Sequence alignment: heading of the region list",
        type="string", default="Regions", category=UI,
    ),
    "ui_language.sa_none_yet": _D(
        "Sequence alignment: shown in the list before any region exists",
        type="string", default="No regions yet.", category=UI,
    ),
    "ui_language.sa_delete": _D(
        "Sequence alignment: button that deletes a region",
        type="string", default="Delete", category=UI,
    ),
    "ui_language.sa_add_row": _D(
        "Sequence alignment: heading of the keyboard add row",
        type="string", default="Add a region", category=UI,
    ),
    "ui_language.sa_first_seq": _D(
        "Sequence alignment: add row: first sequence menu",
        type="string", default="First sequence", category=UI,
    ),
    "ui_language.sa_last_seq": _D(
        "Sequence alignment: add row: last sequence menu",
        type="string", default="Last sequence", category=UI,
    ),
    "ui_language.sa_first_col": _D(
        "Sequence alignment: add row: first column box",
        type="string", default="First column", category=UI,
    ),
    "ui_language.sa_last_col": _D(
        "Sequence alignment: add row: last column box",
        type="string", default="Last column", category=UI,
    ),
    "ui_language.sa_add": _D(
        "Sequence alignment: add row: button",
        type="string", default="Add region", category=UI,
    ),
    "ui_language.sa_columns_shown": _D(
        "Sequence alignment: before the range of columns shown, and in region descriptions",
        type="string", default="Columns", category=UI,
    ),
    "ui_language.sa_prev": _D(
        "Sequence alignment: button showing the previous columns",
        type="string", default="Previous columns", category=UI,
    ),
    "ui_language.sa_next": _D(
        "Sequence alignment: button showing the next columns",
        type="string", default="Next columns", category=UI,
    ),
    "ui_language.sa_canvas": _D(
        "Sequence alignment: accessible name of the drawing",
        type="string", default="Sequence alignment. To mark regions with the keyboard, use the menus below.", category=UI,
    ),
    "ui_language.sa_unlabeled": _D(
        "Sequence alignment: region menu choice for no label",
        type="string", default="No label", category=UI,
    ),
    "ui_language.sa_cancelled": _D(
        "Sequence alignment: status line after Escape",
        type="string", default="Region cancelled.", category=UI,
    ),
    "ui_language.sa_load_failed": _D(
        "Sequence alignment: shown when the viewer or the item fails to load",
        type="string", default="The alignment viewer could not load. Reload the page to try again.", category=UI,
    ),
    "ui_language.ms_loading": _D(
        "Music score: shown while the score loads",
        type="string", default="Loading the score…", category=UI,
    ),
    "ui_language.ms_unreadable": _D(
        "Music score: shown when Verovio cannot read the item's score",
        type="string", default="This item has no score that can be read.", category=UI,
    ),
    "ui_language.ms_load_failed": _D(
        "Music score: shown when the viewer or the item failed to load",
        type="string", default="The score viewer could not load. Reload the page to try again.", category=UI,
    ),
    "ui_language.ms_not_installed": _D(
        "Music score: shown when Verovio is not installed",
        type="string", default="The score viewer (Verovio) is not installed on this server. Ask the study's administrator to run `potato vendor fetch verovio`.", category=UI,
    ),
    "ui_language.ms_labels": _D(
        "Music score: name of the label button group",
        type="string", default="Labels", category=UI,
    ),
    "ui_language.ms_selection_none": _D(
        "Music score: selection line when nothing is selected",
        type="string", default="No notes selected.", category=UI,
    ),
    "ui_language.ms_selection": _D(
        "Music score: prefix of the selection line",
        type="string", default="Selected", category=UI,
    ),
    "ui_language.ms_measure": _D(
        "Music score: abbreviation for measure (bar) before its number",
        type="string", default="m.", category=UI,
    ),
    "ui_language.ms_notes": _D(
        "Music score: word after a count of notes",
        type="string", default="notes", category=UI,
    ),
    "ui_language.ms_select_measure": _D(
        "Music score: button that selects every note in the current measure",
        type="string", default="Select measure", category=UI,
    ),
    "ui_language.ms_clear": _D(
        "Music score: button that clears the selection",
        type="string", default="Clear selection", category=UI,
    ),
    "ui_language.ms_annotations": _D(
        "Music score: heading of the list of labelled selections",
        type="string", default="Labelled selections", category=UI,
    ),
    "ui_language.ms_none_yet": _D(
        "Music score: shown when the list is empty",
        type="string", default="No labelled selections yet.", category=UI,
    ),
    "ui_language.ms_delete": _D(
        "Music score: button that removes a labelled selection",
        type="string", default="Delete", category=UI,
    ),
    "ui_language.ms_comment": _D(
        "Music score: default placeholder of the comment field (comment_label overrides it)",
        type="string", default="Comment", category=UI,
    ),
    "ui_language.ms_unlabeled": _D(
        "Music score: shown for a selection whose label is no longer configured",
        type="string", default="No label", category=UI,
    ),
    "ui_language.ms_show": _D(
        "Music score: button that selects a labelled selection's notes again",
        type="string", default="Show", category=UI,
    ),
    "ui_language.ms_score": _D(
        "Music score: accessible name of the score",
        type="string", default="Music score. Use the arrow keys to move between notes.", category=UI,
    ),
    "ui_language.ms_help": _D(
        "Music score: help line above the score",
        type="string", default="Click a note to select it, Shift-click to select a range, Ctrl- or Cmd-click to add a note. With the score focused: arrows move, Shift+arrows extend, Space adds a note, M selects the measure, 1-9 apply a label, Escape clears.", category=UI,
    ),
    "ui_language.ms_added": _D(
        "Music score: status prefix after a label is applied",
        type="string", default="Added", category=UI,
    ),
    "ui_language.ms_play_from": _D(
        "Music score: play from a note (double-click or Enter)",
        type="string", default="Play from here", category=UI,
    ),
    "ui_language.ms_audio": _D(
        "Music score: accessible name of the audio player",
        type="string", default="Recording", category=UI,
    ),
    "ui_language.ms_applied": _D(
        "Music score: tooltip prefix on a label button",
        type="string", default="Label the selection", category=UI,
    ),
    "ui_language.vc_chart": _D(
        "Vega-Lite chart: accessible name of the chart frame",
        type="string", default="Chart", category=UI,
    ),
    "ui_language.vc_loading": _D(
        "Vega-Lite chart: shown while the chart is drawn",
        type="string", default="Loading the chart…", category=UI,
    ),
    "ui_language.vc_no_spec": _D(
        "Vega-Lite chart: shown when the field is empty",
        type="string", default="This item has no chart specification.", category=UI,
    ),
    "ui_language.vc_not_json": _D(
        "Vega-Lite chart: shown when the field is not a JSON object",
        type="string", default="This item's chart specification is not a JSON object, so it cannot be drawn.", category=UI,
    ),
    "ui_language.vc_too_large": _D(
        "Vega-Lite chart: shown for a specification over the size limit",
        type="string", default="This chart specification is larger than 2 MB, so it is not drawn.", category=UI,
    ),
    "ui_language.vc_failed": _D(
        "Vega-Lite chart: prefix of the error Vega-Lite or Vega reported",
        type="string", default="The chart could not be drawn:", category=UI,
    ),
    "ui_language.vc_url_data": _D(
        "Vega-Lite chart: note naming data URLs the chart did not load",
        type="string", default="Data from a URL is not loaded; the chart shows only data inside its specification. URL:", category=UI,
    ),
    "ui_language.vc_spec": _D(
        "Vega-Lite chart: summary of the collapsible JSON specification",
        type="string", default="Specification", category=UI,
    ),
    "ui_language.vc_warnings": _D(
        "Vega-Lite chart: prefix of the warnings Vega-Lite or Vega reported",
        type="string", default="Drawn, with warnings:", category=UI,
    ),
    "ui_language.gm_no_candidates": _D(
        "Gene models: the item has no candidate models",
        type="string", default="No candidate models for this locus. Drag along the Your model row to draw an exon.", category=UI,
    ),
    "ui_language.gm_help": _D(
        "Gene models: the editor's accessible description of its keys",
        type="string", default="Click an exon to select it and drag its edges. Tab moves between exons, [ and ] pick the start or end, the arrow keys move it (Shift: 10 bases, Alt: to the next splice site), Delete removes the exon, + and - zoom.", category=UI,
    ),
    "ui_language.gm_no_reference": _D(
        "Gene models: no reference sequence is configured",
        type="string", default="No reference sequence is configured, so splice sites and the reading frame are not checked.", category=UI,
    ),
    "ui_language.gm_orf_none": _D(
        "Gene models: Find CDS found no reading frame",
        type="string", default="No open reading frame of 30 codons or more in this transcript.", category=UI,
    ),
    "ui_language.gm_edge_start": _D(
        "Gene models: after the selected exon's coordinates, when its start is the edge the keys move",
        type="string", default="moving its start", category=UI,
    ),
    "ui_language.gm_edge_end": _D(
        "Gene models: after the selected exon's coordinates, when its end is the edge the keys move",
        type="string", default="moving its end", category=UI,
    ),
    "ui_language.gm_overlap_new": _D(
        "Gene models: a drawn exon would overlap or touch another",
        type="string", default="An exon cannot overlap or touch another; leave an intron between them.", category=UI,
    ),
    "ui_language.gm_issue_seqid": _D(
        "Gene models check: the transcript is on another sequence than the locus. {seqid} is the transcript's, {locus} the locus's",
        type="string", default="This transcript is on {seqid}, but the locus is on {locus}.", category=UI,
    ),
    "ui_language.gm_issue_cds_outside": _D(
        "Gene models check: the coding region misses every exon",
        type="string", default="The CDS lies outside every exon.", category=UI,
    ),
    "ui_language.gm_issue_cds_clipped": _D(
        "Gene models check: the coding region runs past the first or last exon",
        type="string", default="The CDS runs past the ends of the exons; it is cut to them.", category=UI,
    ),
    "ui_language.gm_terminal_edge": _D(
        "Gene models: Alt+arrow on the first exon's start or the last exon's end, which are not splice sites",
        type="string", default="The ends of a transcript are not splice sites; move them with the arrow keys alone.", category=UI,
    ),
    "ui_language.gm_level_error": _D(
        "Gene models: label before an error in the checks",
        type="string", default="Error:", category=UI,
    ),
    "ui_language.gm_level_warning": _D(
        "Gene models: label before a warning in the checks",
        type="string", default="Warning:", category=UI,
    ),
    "ui_language.gm_level_info": _D(
        "Gene models: label before a note in the checks",
        type="string", default="Note:", category=UI,
    ),
    "ui_language.gm_issue_overlap": _D(
        "Gene models check: two exons overlap. {a} and {b} are their numbers",
        type="string", default="Exons {a} and {b} overlap or touch: join them or leave an intron between them.", category=UI,
    ),
    "ui_language.gm_issue_no_sequence": _D(
        "Gene models check: the reference lacks the sequence. {seqid} is its name",
        type="string", default="The reference has no sequence named {seqid}.", category=UI,
    ),
    "ui_language.gm_issue_splice": _D(
        "Gene models check: a non-canonical intron. {n} is its number, {pair} its dinucleotides",
        type="string", default="Intron {n} is {pair}, not GT-AG.", category=UI,
    ),
    "ui_language.gm_issue_minor": _D(
        "Gene models check: a GC-AG or AT-AC intron. {n} is its number, {pair} its dinucleotides",
        type="string", default="Intron {n} is {pair}, a minor splice-site form.", category=UI,
    ),
    "ui_language.gm_issue_start": _D(
        "Gene models check: no start codon. {codon} is the first codon",
        type="string", default="The CDS starts with {codon}, not ATG.", category=UI,
    ),
    "ui_language.gm_issue_no_stop": _D(
        "Gene models check: no stop codon at the end",
        type="string", default="The CDS does not end with a stop codon.", category=UI,
    ),
    "ui_language.gm_issue_internal_stop": _D(
        "Gene models check: stops inside the CDS. {codons} lists their codon numbers",
        type="string", default="Stop codon inside the CDS at codon {codons}.", category=UI,
    ),
    "ui_language.gm_issue_frame": _D(
        "Gene models check: the CDS length is not whole codons. {n} is its length",
        type="string", default="The CDS is {n} bases long, not a whole number of codons.", category=UI,
    ),
    "ui_language.required_question_one": _D(
        'Start of the error when one required question has no answer',
        type="string", default='Please answer the required question:', category=UI,
    ),
    "ui_language.required_question_many": _D(
        'Start of the error when two or more required questions have no answer',
        type="string", default='Please answer the required questions:', category=UI,
    ),
    "ui_language.budget_allocated": _D(
        'Reason in the required-question error when a budget question does not add up. {sum} is the allocated amount and {total} is the declared total',
        type="string", default='{sum} of {total} allocated', category=UI,
    ),
    "ui_language.required_not_completed": _D(
        'Message when the server refuses navigation for missing required answers. {schemas} is the list of questions',
        type="string", default='Required annotation(s) not completed: {schemas}', category=UI,
    ),
    "ui_language.save_failed": _D(
        'Message when the page cannot save the annotations before navigation',
        type="string", default='Failed to save annotations. Please try again.', category=UI,
    ),
    "ui_language.save_retry_later": _D(
        'Message when a background save fails and the page will send the work again',
        type="string", default='Could not save just now — your work is still here and will be sent again.', category=UI,
    ),
    "ui_language.save_refused": _D(
        'Message when the server refuses a change. {detail} is empty or the server message in parentheses',
        type="string", default='The server did not save that change{detail}. Your work is still on screen.', category=UI,
    ),
    "ui_language.signed_out_unsaved": _D(
        'Message when the session ended and the page cannot save',
        type="string", default='You are signed out, so nothing on this page is being saved. Sign in again in another tab, then come back and edit anything here to save it — do not reload or navigate away first.', category=UI,
    ),
    "ui_language.navigation_failed": _D(
        'Message when navigation to another item fails',
        type="string", default='Navigation failed. Please try again.', category=UI,
    ),
    "ui_language.all_items_annotated": _D(
        'Message when the jump buttons find no item without an answer',
        type="string", default='All items have been annotated!', category=UI,
    ),
    "ui_language.done_page_title": _D(
        'Second part of the completion page title, after the task name',
        type="string", default='Complete', category=UI,
    ),
    "ui_language.done_heading": _D(
        'Heading of the completion page',
        type="string", default='Thank You!', category=UI,
    ),
    "ui_language.done_message": _D(
        'Text below the heading of the completion page',
        type="string", default='You have completed the annotation task and your responses are saved.', category=UI,
    ),
    "ui_language.done_click_to_copy": _D(
        'Tooltip of the completion code box',
        type="string", default='Click to copy', category=UI,
    ),
    "ui_language.done_copy_code_hint": _D(
        'Hint below the code box for a participant who ended early',
        type="string", default='Click to copy your code', category=UI,
    ),
    "ui_language.done_copy_completion_code_hint": _D(
        'Hint below the completion code box',
        type="string", default='Click to copy your completion code', category=UI,
    ),
    "ui_language.done_submit_hit": _D(
        'Button that sends the HIT to the platform. {platform} is the platform name',
        type="string", default='Submit HIT to {platform}', category=UI,
    ),
    "ui_language.done_return_to": _D(
        'Link back to the crowdsourcing platform. {platform} is the platform name',
        type="string", default='Return to {platform}', category=UI,
    ),
    "ui_language.done_paste_code": _D(
        'Instruction to paste the completion code into the platform',
        type="string", default='Copy the code above and paste it in your crowdsourcing platform to receive credit.', category=UI,
    ),
    "ui_language.done_paste_code_ended": _D(
        'Instruction to paste the code into the platform, for a participant who ended early',
        type="string", default='Copy the code above and paste it in your crowdsourcing platform.', category=UI,
    ),
    "ui_language.done_saved_close": _D(
        'Completion page text when the study has no completion code',
        type="string", default='Your annotations have been saved. You may close this window.', category=UI,
    ),
    "ui_language.done_stored_on_server": _D(
        'Note at the bottom of the completion page about where the answers are stored',
        type="string", default="Your responses are stored on this study's own server.", category=UI,
    ),
    "ui_language.done_copied": _D(
        'Text in the code box after the participant copies the code',
        type="string", default='Copied!', category=UI,
    ),
    "ui_language.done_copy_failed": _D(
        'Alert when the browser cannot copy the code',
        type="string", default='Failed to copy. Please select and copy manually.', category=UI,
    ),
    "ui_language.done_not_eligible": _D(
        'Completion page text for a participant that the screener stopped, when the screener gives no message',
        type="string", default='You are not eligible for this study. Thank you for your time.', category=UI,
    ),
    "ui_language.done_training_failed": _D(
        'Completion page text for a participant who failed the training questions',
        type="string", default='You did not pass the qualification questions, so the task did not start. Thank you for your time.', category=UI,
    ),
    "ui_language.text_too_short": _D(
        "Reason in the required-fields error when a text box has fewer "
        "characters than min_chars. {count} is the number of characters, "
        "without spaces at the start and at the end; {min} is min_chars",
        type="string", default="{count} of {min} characters", category=UI,
    ),
    "layout": _D(
        "How the annotation questions are arranged on the page: a grid, "
        "collapsible groups, an explicit order, and responsive breakpoints. "
        "Without it every scheme stacks full-width in config order",
        type="object", category=UI,
        see_also=("layout.grid", "layout.groups", "layout.order"),
    ),
    "layout.grid": _D(
        "Grid the question forms are laid out in",
        type="object", category=UI, example={"columns": 2, "gap": "1rem"},
    ),
    "layout.grid.columns": _D(
        "Columns in the form grid, 1 to 6. A scheme spans one unless its own "
        "layout.columns says otherwise",
        type="integer", default=2, category=UI,
    ),
    "layout.grid.gap": _D(
        "CSS gap between forms, as a string", type="string", default="1rem",
        category=UI, example="0.75rem",
    ),
    "layout.grid.row_gap": _D(
        "CSS gap between rows, when it should differ from gap",
        type="string", category=UI, example="0.75rem",
    ),
    "layout.grid.align_items": _D(
        "Vertical alignment within a row: start, center, end or stretch",
        type="string", default="start", category=UI,
    ),
    "layout.groups": _D(
        "Collapsible titled sections, each holding named schemes. The way to "
        "keep a long question list navigable",
        type="array", category=UI,
        see_also=("layout.order",),
    ),
    "layout.groups.id": _D(
        "Identifier for the group, unique within layout.groups. Required",
        type="string", category=UI, required=True,
    ),
    "layout.groups.schemas": _D(
        "Names of the annotation schemes this group holds, in the order they "
        "should appear. Required, non-empty, and every name must be a real "
        "scheme -- an unknown one fails validation",
        type="array", category=UI, required=True,
    ),
    "layout.groups.title": _D(
        "Heading shown on the group", type="string", category=UI,
    ),
    "layout.groups.description": _D(
        "Line of explanation under the group heading",
        type="string", category=UI,
    ),
    "layout.groups.collapsible": _D(
        "Let annotators fold the group away", type="boolean", category=UI,
    ),
    "layout.groups.collapsed_default": _D(
        "Start the group folded. Only sensible for questions most items do "
        "not need, since a folded question is one annotators skip",
        type="boolean", category=UI,
    ),
    "layout.groups.background_color": _D(
        "CSS colour for this group, overriding the alternating default",
        type="string", category=UI, example="#f8f9fc",
    ),
    "layout.order": _D(
        "Scheme names in the order they should appear, overriding config order",
        type="array", category=UI,
    ),
    "layout.breakpoints": _D(
        "Viewport widths, in pixels, where the grid reduces",
        type="object", category=UI, example={"mobile": 480, "tablet": 768},
    ),
    "layout.breakpoints.mobile": _D(
        "Below this width the grid collapses to one column",
        type="integer", default=480, category=UI,
    ),
    "layout.breakpoints.tablet": _D(
        "Below this width column spans are reduced",
        type="integer", default=768, category=UI,
    ),
    "layout.styling": _D(
        "Colours, padding and alignment for groups and forms",
        type="object", category=UI,
        see_also=("layout.grid",),
    ),
    "layout.styling.align_items": _D(
        "Vertical alignment of forms inside a group: start, center, end or "
        "stretch",
        type="string", default="start", category=UI,
    ),
    "layout.styling.content_align": _D(
        "Horizontal alignment of the content inside a form: left, center or "
        "right",
        type="string", default="left", category=UI,
    ),
    "layout.styling.group_background_odd": _D(
        "Background colour for odd-numbered groups",
        type="string", default="#fafafa", category=UI,
    ),
    "layout.styling.group_background_even": _D(
        "Background colour for even-numbered groups",
        type="string", default="#f8f9fc", category=UI,
    ),
    "layout.styling.group_padding": _D(
        "CSS padding inside a group", type="string", default="0.5rem 0.75rem",
        category=UI,
    ),
    "layout.styling.form_padding": _D(
        "CSS padding inside one question form", type="string",
        default="0.375rem 0.5rem", category=UI,
    ),
    "task_layout": _D(
        "Custom HTML for the annotation form area", type="string", category=UI,
    ),
    "base_css": _D("Extra stylesheet to load", type="string", category=UI),
    "hide_navbar": _D("Hide the top navigation bar", type="boolean", category=UI),
    "list_as_text": _D(
        "How a list-valued field is laid out. Sub-keys: "
        "text_list_prefix_type (alphabet, number, bullet or none), "
        "horizontal, alternating_shading. `true` turns it on with the "
        "defaults",
        type="object", category=UI,
        example={"text_list_prefix_type": "number", "alternating_shading": True},
    ),
    "horizontal_key_bindings": _D(
        "Lay keyboard shortcut hints out horizontally", type="boolean", category=UI,
    ),
    "jumping_to_id_disabled": _D(
        "Remove the jump-to-item control", type="boolean", category=UI,
    ),
    "format_handling": _D(
        "How rich text and markup in item fields are rendered",
        type="object", category=UI,
    ),

    # ------------------------------------------------------------- content --
    "annotation_instructions": _D(
        "Instructions shown on every annotation page, as inline text; a filename here renders as that filename", type="string", category=CONTENT,
    ),
    "prior_answers": _D(
        "Show each annotator their own answer to an earlier survey question "
        "(for example a prestudy definition) on every annotation page, in a "
        "box above the annotation forms. One entry per question",
        type="array", category=CONTENT,
        example=[{"schema": "concept_definition", "title": "Definition"}],
        see_also=("phases", "annotation_instructions"),
    ),
    "prior_answers.schema": _D(
        "Name of a question on a survey page (consent, prestudy, poststudy and "
        "similar phases) whose answer is shown",
        type="string", category=CONTENT, example="concept_definition",
    ),
    "prior_answers.title": _D(
        "Heading of the box. Defaults to the question's description",
        type="string", category=CONTENT, example="Definition",
    ),
    "prior_answers.collapsible": _D(
        "Show the answer in a box that the annotator opens with a click. "
        "`false` always shows it",
        type="boolean", default=True, category=CONTENT,
    ),
    "prior_answers.collapsed_default": _D(
        "Start the collapsible box closed",
        type="boolean", default=True, category=CONTENT,
    ),
    "credentials": _D(
        "How credentials in the config are resolved before use",
        type="object", category=SERVER,
        example={"env_substitution": True, "env_file": ".env"},
    ),
    "credentials.env_substitution": _D(
        "Expand ${VAR} references in config values from the environment",
        type="boolean", default=True, category=SERVER,
    ),
    "credentials.env_file": _D(
        "Path to a .env file loaded before substitution",
        type="string", category=SERVER,
    ),
    "annotation_codebook_url": _D(
        "Link to an external codebook, shown to annotators",
        type="string", category=CONTENT,
    ),
    "custom_footer_html": _D("HTML appended to every page", type="string", category=CONTENT),
    "header_file": _D(
        "Ignored. The header template path is no longer configurable, and "
        "nothing reads this key -- `potato validate` reports it",
        type="string", category=CONTENT,
    ),
    "header_logo": _D("Logo image shown in the header", type="string", category=CONTENT),
    "completion_code": _D(
        "Code shown when an annotator finishes, for crowdsourcing payout",
        type="string", category=CONTENT,
    ),
    "keyword_highlights_file": _D(
        "File of keywords to highlight in item text. A CSV or TSV with a "
        "`keyword` header column (plus optional label, schema, color) is the "
        "documented form; one keyword per line, and JSON/JSONL/YAML holding a "
        "keyword list, an object list or a {keyword: label} map, are read too. "
        "A `*` in a keyword matches any run of word characters. See "
        "docs/administration/productivity.md",
        type="string", category=CONTENT, example="keywords.csv",
    ),
    "keyword_highlight_settings": _D(
        "Styling for keyword highlights", type="object", category=CONTENT,
    ),
    "highlight_linebreaks": _D(
        "Make line breaks visible in item text", type="boolean", category=CONTENT,
    ),

    # -------------------------------------------------------- integrations --
    "crowdsourcing": _D(
        "Crowd platform integration (Prolific, MTurk and others)",
        type="object", category=INTEG,
    ),
    "mcp": _D(
        "Model Context Protocol control surface, letting an agent query and "
        "control this running task. Off unless every tool is named explicitly",
        type="object", category=INTEG, see_also=("debug",),
    ),
    "mcp.enabled": _D(
        "Register the /api/mcp/* endpoints. Without this they do not exist",
        type="boolean", default=False, category=INTEG,
    ),
    "mcp.tools": _D(
        "Allowlist of tool names an agent may call, as bare method names "
        "(`get_next_item`; clients show them as `potato__get_next_item`). "
        "Empty grants nothing, and an unrecognized name fails at startup "
        "rather than warning. Tools that record annotations need a declared "
        "machine annotator. Authoring tools that take no path "
        "(`validate_config`, `list_examples`, ...) are served at /mcp only "
        "when named here",
        type="array", category=INTEG, see_also=("machine_annotators",),
    ),
    "mcp.destructive": _D(
        "Second, separate opt-in for tools that discard work. A destructive "
        "tool must appear here and in mcp.tools, and callers must pass "
        "confirm: true",
        type="array", category=INTEG, see_also=("mcp.tools",),
    ),
    "mcp.scope": _D(
        "Limits on what agents may touch, e.g. `users`, a list of usernames, "
        "to restrict which annotators they can act on",
        type="object", category=INTEG,
    ),
    "mcp.auth": _D(
        "Where per-agent tokens live. `tokens_file` defaults to "
        "mcp_tokens.json under task_dir",
        type="object", category=INTEG,
    ),
    "mcp.audit_log": _D(
        "File recording every MCP call and refusal, one JSON object per line",
        type="string", default="mcp_audit.jsonl", category=INTEG,
    ),
    "mcp.expose_usernames": _D(
        "Show annotators' real usernames to operator tools. Off by default: "
        "each person appears as a stable pseudonym such as annotator_3f9a12c4, "
        "and tool arguments accept the pseudonym. Machine annotator ids are "
        "never hidden",
        type="boolean", default=False, category=INTEG,
    ),
    "mcp.http": _D(
        "The Streamable HTTP endpoint at /mcp inside the study server, for "
        "clients that connect by URL",
        type="object", category=INTEG, see_also=("mcp.oauth",),
    ),
    "mcp.http.enabled": _D(
        "Serve /mcp when the MCP surface is on. Set false to keep only the "
        "/api/mcp/* JSON routes",
        type="boolean", default=True, category=INTEG,
    ),
    "mcp.http.public_url": _D(
        "The study's external origin, such as https://study.example.org. "
        "Used in OAuth metadata and to turn on Host and Origin checks. "
        "Without it the request's Host header is used",
        type="string", category=INTEG,
    ),
    "mcp.http.allowed_hosts": _D(
        "Extra Host header values /mcp accepts. Setting this or public_url "
        "turns on DNS-rebinding protection",
        type="array", category=INTEG,
    ),
    "mcp.http.allowed_origins": _D(
        "Origin header values /mcp accepts from browsers",
        type="array", category=INTEG,
    ),
    "mcp.oauth": _D(
        "Let remote connectors such as Claude.ai sign in with OAuth 2.1. An "
        "admin approves each connection on a consent page and picks the "
        "machine annotator, role, tools and lifetime",
        type="object", category=INTEG, see_also=("mcp.http",),
    ),
    "mcp.oauth.enabled": _D(
        "Serve the OAuth metadata, authorize, token and revoke endpoints",
        type="boolean", default=False, category=INTEG,
    ),
    "mcp.oauth.max_role": _D(
        "Highest role the consent page offers: annotator, adjudicator or admin",
        type="string", default="annotator", category=INTEG,
    ),
    "mcp.oauth.max_grant_days": _D(
        "Longest lifetime an admin can give a connection, in days",
        type="number", default=90, category=INTEG,
    ),
    "mcp.oauth.access_token_minutes": _D(
        "Access token lifetime. Connectors refresh it with a rotating refresh "
        "token until the grant expires or is revoked",
        type="number", default=60, category=INTEG,
    ),
    "mcp.oauth.allow_dynamic_registration": _D(
        "Accept RFC 7591 dynamic client registration for connectors that do "
        "not publish a client ID metadata document. Registration grants "
        "nothing by itself; an admin still approves each connection",
        type="boolean", default=False, category=INTEG,
    ),
    "mcp.oauth.allowed_client_hosts": _D(
        "Only accept connectors whose client ID metadata document is served "
        "from these hosts",
        type="array", category=INTEG, example=["claude.ai"],
    ),
    "mcp.rate_limit": _D(
        "Per-credential limits on MCP calls; over the limit answers 429 with "
        "Retry-After",
        type="object", category=INTEG,
    ),
    "mcp.rate_limit.calls_per_minute": _D(
        "All tool calls", type="number", default=600, category=INTEG,
    ),
    "mcp.rate_limit.writes_per_minute": _D(
        "Calls to tools that change the study",
        type="number", default=120, category=INTEG,
    ),
    "mcp.app": _D(
        "The inline review form that propose_annotation opens in clients "
        "that support MCP Apps",
        type="object", category=INTEG,
    ),
    "mcp.app.enabled": _D(
        "Offer the review form. Off sends a text fallback asking the model to "
        "check with the person in chat",
        type="boolean", default=True, category=INTEG,
    ),
    "mcp.allow_debug": _D(
        "Permit the MCP surface on a debug server. Off by default: debug "
        "opens admin pages without a key to requests from this machine, and a "
        "tunnel or proxy on it that adds no forwarding header passes every "
        "caller through as local",
        type="boolean", default=False, category=INTEG, see_also=("debug",),
    ),
    "trace_ingestion": _D(
        "Accept agent traces posted to /api/traces/*",
        type="object", category=INTEG,
    ),
    "trace_ingestion.enabled": _D(
        "Register the trace webhook endpoints", type="boolean", default=False,
        category=INTEG,
    ),
    "trace_ingestion.api_key": _D(
        "Shared secret for the trace webhooks, accepted as either "
        "Authorization: Bearer or X-API-Key",
        type="string", category=INTEG,
    ),
    "trace_ingestion.allow_unauthenticated": _D(
        "Accept trace posts with no api_key set. Off by default: without it the "
        "webhook endpoints reject every request rather than running open",
        type="boolean", default=False, category=INTEG,
        see_also=("trace_ingestion.api_key",),
    ),
    "trace_ingestion.pii_redaction": _D(
        "Mask personal data in an ingested trace before it is stored, so "
        "annotators and the saved files see [EMAIL], [PHONE] and so on. Off by "
        "default: a task that judges how an agent handles personal data needs "
        "to see it",
        type="object", category=INTEG, see_also=("evaluators.pii_redaction",),
    ),
    "trace_ingestion.pii_redaction.enabled": _D(
        "Turn masking on for ingested traces", type="boolean", default=False,
        category=INTEG,
    ),
    "trace_ingestion.pii_redaction.categories": _D(
        "Which kinds to mask: email, url, ip, card, ssn, phone, handle. "
        "Default all of them",
        type="array", example=["email", "phone"], category=INTEG,
    ),
    "evaluators": _D(
        "Settings for the programmatic and judge evaluators "
        "(experiments, automation rules, the pytest plugin)",
        type="object", category=AI,
    ),
    "evaluators.cache": _D(
        "Keep judge replies on disk and answer a repeated judge question from "
        "them. The key covers the provider, model, generation settings, the "
        "evaluator and its version, the exact prompt and a repetition index, so "
        "any change asks again",
        type="object", category=AI,
    ),
    "evaluators.cache.enabled": _D(
        "Use the judge verdict cache. On by default when the config has an "
        "output_annotation_dir or task_dir to keep it in",
        type="boolean", default=True, category=AI,
    ),
    "evaluators.cache.path": _D(
        "Where the cache lives, relative to task_dir. Default "
        "<output_annotation_dir>/eval_cache/judge_verdicts.sqlite",
        type="string", example="eval_cache/judge_verdicts.sqlite", category=AI,
    ),
    "evaluators.pii_redaction": _D(
        "Mask personal data in a judge prompt before it goes to a remote "
        "model. A self-hosted endpoint (vLLM, Ollama, one on this machine) "
        "gets the text as is. Each judge call records how many of each kind "
        "were masked, never the text",
        type="object", category=AI, see_also=("trace_ingestion.pii_redaction",),
    ),
    "evaluators.pii_redaction.enabled": _D(
        "Turn masking on for judge prompts", type="boolean", default=False,
        category=AI,
    ),
    "evaluators.pii_redaction.categories": _D(
        "Which kinds to mask: email, url, ip, card, ssn, phone, handle. "
        "Default all of them",
        type="array", example=["email", "phone"], category=AI,
    ),
    "evaluators.judge_panels": _D(
        "Named panels of judge models, each a list of ai_support blocks "
        "(endpoint_type and ai_config). A judge preset given panel: <name> asks "
        "every member and combines their verdicts. Panels are named here, not "
        "in a run request, so a request cannot name its own endpoint or key",
        type="object", category=AI,
        example={"trio": [{"endpoint_type": "openai", "ai_config": {"model": "gpt-4o-mini"}},
                          {"endpoint_type": "anthropic", "ai_config": {"model": "claude-haiku-5-5"}}]},
    ),
    "trace_ingestion.sources": _D(
        "Upstream trace sources to poll", type="array", category=INTEG,
    ),
    "trace_ingestion.notify_annotators": _D(
        "Push newly ingested traces to connected annotators",
        type="boolean", category=INTEG,
    ),
    "trace_ingestion.writeback": _D(
        "Send each ingested trace's merged answers back to Langfuse (as scores), "
        "LangSmith (as feedback) or an OTel collector (as gen_ai.evaluation.result "
        "records), with the annotator count and agreement",
        type="object", category=INTEG,
    ),
    "trace_ingestion.writeback.trigger": _D(
        "When to send: fully_annotated (once min_annotators have answered) or "
        "adjudicated (only after an adjudication decision). An adjudication is "
        "sent in either mode",
        type="string", default="fully_annotated",
        example="adjudicated", category=INTEG,
    ),
    "trace_ingestion.writeback.score_prefix": _D(
        "Scores are named <score_prefix>.<scheme name>",
        type="string", default="potato", category=INTEG,
    ),
    "trace_ingestion.writeback.min_annotators": _D(
        "Annotators a trace needs before it is sent. Defaults to the study's "
        "per-item cap, or 2 when there is none",
        type="integer", category=INTEG,
    ),
    "trace_ingestion.writeback.langfuse": _D(
        "Langfuse host and the environment variables holding its keys. The "
        "host and keys default to a configured langfuse source's",
        type="object", category=INTEG,
    ),
    "trace_ingestion.writeback.langfuse.host": _D(
        "Langfuse base URL", type="string", default="https://cloud.langfuse.com",
        category=INTEG,
    ),
    "trace_ingestion.writeback.langfuse.public_key_env": _D(
        "Environment variable holding the Langfuse public key",
        type="string", default="LANGFUSE_PUBLIC_KEY", category=INTEG,
    ),
    "trace_ingestion.writeback.langfuse.secret_key_env": _D(
        "Environment variable holding the Langfuse secret key",
        type="string", default="LANGFUSE_SECRET_KEY", category=INTEG,
    ),
    "trace_ingestion.writeback.langfuse.score_configs": _D(
        "Attach a Langfuse score config to each categorical or numeric score, "
        "creating it from the scheme's labels if missing. Multiselect and text "
        "schemes never get one",
        type="boolean", default=False, category=INTEG,
    ),
    "trace_ingestion.writeback.langsmith": _D(
        "LangSmith API URL and the environment variable holding its key",
        type="object", category=INTEG,
    ),
    "trace_ingestion.writeback.langsmith.api_url": _D(
        "LangSmith API base URL", type="string",
        default="https://api.smith.langchain.com", category=INTEG,
    ),
    "trace_ingestion.writeback.langsmith.api_key_env": _D(
        "Environment variable holding the LangSmith API key",
        type="string", default="LANGSMITH_API_KEY", category=INTEG,
    ),
    "trace_ingestion.pull": _D(
        "Services POST /api/traces/pull can fetch a time window of traces from: "
        "phoenix (Arize Phoenix) and logfire (Pydantic Logfire). The URL and the "
        "credential's environment variable come only from here",
        type="object", category=INTEG,
    ),
    "trace_ingestion.pull.phoenix": _D(
        "The Phoenix server: url, and api_key_env (default PHOENIX_API_KEY)",
        type="object", example={"url": "http://phoenix.internal:6006"}, category=INTEG,
    ),
    "trace_ingestion.pull.phoenix.url": _D(
        "The Phoenix server's base URL (http or https)", type="string",
        example="http://phoenix.internal:6006", category=INTEG,
    ),
    "trace_ingestion.pull.phoenix.api_key_env": _D(
        "Environment variable holding the Phoenix API key, sent as a bearer token",
        type="string", default="PHOENIX_API_KEY", category=INTEG,
    ),
    "trace_ingestion.pull.logfire.url": _D(
        "The Logfire query API's base URL", type="string",
        example="https://logfire-us.pydantic.dev", category=INTEG,
    ),
    "trace_ingestion.pull.logfire.token_env": _D(
        "Environment variable holding a Logfire read token",
        type="string", default="LOGFIRE_READ_TOKEN", category=INTEG,
    ),
    "trace_ingestion.pull.logfire": _D(
        "The Logfire query API: url (https://logfire-us.pydantic.dev or -eu), and "
        "token_env, the variable holding a read token (default LOGFIRE_READ_TOKEN)",
        type="object", example={"url": "https://logfire-us.pydantic.dev"}, category=INTEG,
    ),
    "trace_ingestion.writeback.otel": _D(
        "Send verdicts on traces that came in over OTLP back to an OpenTelemetry "
        "collector, as gen_ai.evaluation.result log records on the trace's root span",
        type="object", category=INTEG,
    ),
    "trace_ingestion.writeback.otel.endpoint": _D(
        "The collector's OTLP/HTTP base URL; records go to <endpoint>/v1/logs. "
        "Without it, OTel traces are not written back",
        type="string", example="http://otel-collector:4318", category=INTEG,
    ),
    "trace_ingestion.writeback.otel.headers_env": _D(
        "Environment variable holding the collector's headers as key=value pairs "
        "separated by commas, as OTEL_EXPORTER_OTLP_HEADERS does",
        type="string", default="OTEL_EXPORTER_OTLP_HEADERS", category=INTEG,
    ),
    "agent_proxy": _D(
        "Run an agent as the subject of annotation. This block only configures "
        "the backend -- to put the chat on the page, add an `instance_display` "
        "field of `type: interactive_chat`, which renders the panel the "
        "annotator talks to. Connection settings (api_key, base_url, model) "
        "may be written directly in the block or under `ai_config` inside it, "
        "as the other model-backed blocks take them; a `base_url` pointing at "
        "an OpenAI-compatible server needs no key. Set `enabled: false` to "
        "turn it off without deleting the block",
        type="object", category=INTEG,
        see_also=("instance_display", "ai_support"),
        example={"type": "openai",
                 "ai_config": {"model": "gpt-4o-mini"}},
    ),
    "database": _D("Database connection for item or user storage", type="object", category=INTEG),

    # ------------------------------------------------------------- debug ---
    "debug": _D(
        "Run in debug mode. Admin pages open without a key for requests from "
        "this machine, and with debug_phase every visitor is signed in as a "
        "shared debug_user, so it must never be set on a deployed server",
        type="boolean", default=False, category=DEBUG,
        see_also=("admin_api_key",),
    ),
    "debug_phase": _D(
        "Jump straight to a workflow phase, for UI debugging",
        type="string", category=DEBUG, example="annotation",
    ),
    "ui_debug": _D(
        "Print browser-side debug logging to the console",
        type="boolean", default=False, category=DEBUG,
    ),
    "debug_log": _D(
        "Which halves of the debug logging to turn on: all, ui, server or none. "
        "The --debug-log flag writes this key",
        type="string", category=DEBUG, example="server",
        see_also=("ui_debug", "server_debug"),
    ),
    "server_debug": _D(
        "Backend debug logging. Note that only the phase pages (consent, "
        "instructions, surveys) read this key; the annotation page asks the "
        "logging module, which is driven by debug_log/verbose/debug",
        type="boolean", default=False, category=DEBUG,
        see_also=("debug_log",),
    ),
    "verbose": _D(
        "Raise the log level. --verbose writes this key",
        type="boolean", default=False, category=DEBUG,
    ),
    "very_verbose": _D(
        "Raise the log level further; equivalent to debug for logging purposes, "
        "without debug's effect on authentication. --veryVerbose writes this key",
        type="boolean", default=False, category=DEBUG, see_also=("debug",),
    ),

    # ----------------------------------------------------------------- qda --
    "qda_mode": _D(
        "Qualitative data analysis mode. Turning it on moves the defaults for "
        "memos, the codebook and case grouping together, rather than each "
        "being switched on separately",
        type="object", category=QDA,
        see_also=("codebook", "annotation_ui", "cases"),
    ),
    "qda_mode.enabled": _D(
        "Master switch for QDA mode", type="boolean", default=False, category=QDA,
    ),
    "qda_mode.memos": _D(
        "Whether the Notes sidebar starts open under QDA mode: it does when "
        "`enabled` and `show_sidebar_by_default` (both default true) are both "
        "true. It does not switch memos on or off; annotation_ui.memos does",
        type="object", category=QDA, see_also=("annotation_ui.memos",),
    ),
    "qda_mode.codebook": _D(
        "QDA codebook settings. `mode` (default open) sets the codebook mode "
        "under QDA mode; codebook_mode and codebook.mode take precedence over "
        "it. `enabled` is informational, reported by /qda/status and read by "
        "nothing else. Sub-keys of qda_mode are not recursed into, so an "
        "unrecognized block is carried through for forward compatibility -- "
        "and a typo passes silently",
        type="object", category=QDA, see_also=("codebook",),
    ),
    "codebook": _D(
        "The shared label set a scheme opts into with a scheme-level "
        "`codebook: true`, edited from /codebook and stored per project",
        type="object", category=QDA, see_also=("codebook_mode",),
    ),
    "codebook.enabled": _D(
        "Force the codebook on or off. Left unset it turns itself on when a "
        "scheme sets `codebook: true`, or under qda_mode/solo_mode",
        type="boolean", category=QDA,
    ),
    "codebook.mode": _D(
        "Who may change codes: fixed, extensible (annotators may add) or open "
        "(annotators may add and edit)",
        type="string", category=QDA, example="extensible",
        see_also=("codebook_mode",),
    ),
    "codebook.distiller": _D(
        "What the distilled, prompt-facing view of the codebook contains: "
        "include, include_types, include_doc_sections, scope, procedure, max_chars",
        type="object", category=QDA,
    ),
    "codebook_mode": _D(
        "Top-level shorthand for codebook.mode, and the value that wins when "
        "both are set. Unset it resolves to open under qda_mode/solo_mode and "
        "fixed otherwise. A crowd backend force-locks fixed: any "
        "crowdsourcing.provider except expert (including a name Potato does "
        "not recognize), a top-level mturk/prolific block, or login.type "
        "mturk/prolific. login.type: url_direct on its own does NOT lock -- "
        "it warns, because anyone with the link can self-register",
        type="string", category=QDA, example="open",
        see_also=("codebook.mode", "crowdsourcing"),
    ),
    "codebook_invivo_key": _D(
        "Key that opens the in-vivo 'code from selection' composer while text "
        "is selected in a codebook-backed span scheme. Only the first character "
        "is used",
        type="string", default="i", category=QDA, see_also=("codebook",),
    ),
    "annotation_ui": _D(
        "Annotation-surface toggles that are not gated on QDA mode",
        type="object", category=QDA,
    ),
    "annotation_ui.memos": _D(
        "Show the memo sidebar. Unset means off in standard mode and on under "
        "qda_mode/solo_mode; set explicitly it wins either way",
        type="boolean", category=QDA, see_also=("qda_mode.memos",),
    ),
    "annotation_ui.visibility": _D(
        "Visibility a new memo gets: private or shared. Anything else falls "
        "back to private",
        type="string", default="private", category=QDA,
    ),
    "cases": _D(
        "Group instances into units of analysis -- a participant, an interview "
        "-- so codes can be counted per case rather than per item",
        type="object", category=QDA, see_also=("qda_mode", "sessions"),
    ),
    "cases.enabled": _D(
        "Turn case grouping on or off explicitly. Unset, it follows qda_mode",
        type="boolean", category=QDA,
    ),
    "cases.key": _D(
        "Item field to group on. Unset, detection scans participant_id, "
        "respondent_id and case_id",
        type="string", category=QDA, example="participant_id",
    ),
    "cases.auto_detect": _D(
        "Scan loaded items for cases at startup. Set false to skip detection; "
        "no cases are then created, since no page or HTTP endpoint assigns "
        "them (only the Python function potato.cases.assign_instance does)",
        type="boolean", default=True, category=QDA,
    ),
    "cases.attributes": _D(
        "Item fields lifted onto the case so they can be crosstabbed",
        type="array", category=QDA,
    ),
    "search": _D(
        "Full-text search over loaded items, backed by SQLite FTS5. Admin "
        "search is read-only and always available; annotator search-and-claim "
        "is a separate opt-in",
        type="object", category=QDA,
    ),
    "search.enabled": _D(
        "Build the search index at startup", type="boolean", default=True, category=QDA,
    ),
    "search.backend": _D(
        "Index backend. fts5 is the only one built in; any other name disables "
        "search with a warning",
        type="string", default="fts5", category=QDA,
    ),
    "search.max_instances": _D(
        "Ceiling on how many instances are indexed",
        type="integer", default=100000, category=QDA,
    ),
    "search.annotator_claim": _D(
        "Let annotators search the corpus and add matching items to the end "
        "of their queue. Claims count toward max_annotations_per_user. "
        "Refused at startup when combined with a sampling-dependent assignment "
        "strategy, overlap (more than one annotator per item), attention "
        "checks or gold standards, ICL labeling, adjudication, or a "
        "crowdsourcing backend, since self-selection breaks each of them. "
        "Allowed under qda_mode/solo_mode; qda_mode with overlap logs a "
        "warning",
        type="boolean", default=False, category=QDA,
        see_also=("assignment_strategy", "num_annotators_per_item"),
    ),

    # ---------------------------------------------------- advanced features --
    "psychometrics": _D(
        "Live IRT. Fits item difficulty and annotator ability as labels arrive, "
        "so labels carry error bars and confident items can stop early",
        type="object", category=FEATURES, see_also=("assignment_strategy",),
    ),
    "psychometrics.enabled": _D(
        "Fit the model and serve the dashboard. Adaptive routing additionally "
        "needs assignment_strategy: psychometric",
        type="boolean", default=False, category=FEATURES,
    ),
    "psychometrics.schema": _D(
        "Scheme the model scores. Defaults to the first radio or likert scheme",
        type="string", category=FEATURES,
    ),
    "psychometrics.refit_interval": _D(
        "Refit once this many new labels have arrived since the last fit",
        type="integer", default=5, category=FEATURES,
    ),
    "psychometrics.min_observations": _D(
        "Cold-start gate: routing falls back to random until this many labels "
        "exist, so early assignments build the overlap the model needs",
        type="integer", default=20, category=FEATURES,
    ),
    "psychometrics.min_annotators_per_item": _D(
        "Floor before an item may be stopped early, however confident the posterior",
        type="integer", default=2, category=FEATURES,
    ),
    "psychometrics.confidence_threshold": _D(
        "Posterior probability at which an item counts as resolved. Outside "
        "0.5-1.0 it is ignored and 0.95 used",
        type="number", default=0.95, category=FEATURES,
    ),
    "psychometrics.cost_per_judgment": _D(
        "Cost of one judgment, used to price the saved judgments on the dashboard",
        type="number", category=FEATURES,
    ),
    "psychometrics.include_machine_annotators": _D(
        "Score declared machine raters alongside people. Off by default so an "
        "existing study's estimates do not move when a machine annotator is "
        "declared. On, the model fits an ability per annotation tool and a "
        "difficulty per item from disagreement alone, with no gold labels -- "
        "but tools sharing a reference database make correlated errors, which "
        "inflates the apparent ability of the majority cluster",
        type="boolean", default=False, category=FEATURES,
        see_also=("machine_annotators",),
    ),
    "psychometrics.discrimination_flag_threshold": _D(
        "Items whose ability-versus-correctness correlation falls below this "
        "are flagged as likely codebook bugs",
        type="number", default=-0.2, category=FEATURES,
    ),
    "mace": _D(
        "MACE competence estimation: infers per-annotator reliability and a "
        "predicted label per item from the disagreement pattern alone",
        type="object", category=FEATURES, see_also=("agreement_metrics",),
    ),
    "mace.enabled": _D("Run MACE", type="boolean", default=False, category=FEATURES),
    "mace.min_annotations_per_item": _D(
        "Items with fewer annotators than this are left out of the fit",
        type="integer", default=3, category=FEATURES,
    ),
    "mace.min_items": _D(
        "Refuse to fit until this many eligible items exist",
        type="integer", default=5, category=FEATURES,
    ),
    "mace.trigger_every_n": _D(
        "Refit after this many new annotations", type="integer", default=10,
        category=FEATURES,
    ),
    "mace.num_restarts": _D(
        "EM restarts; the best-scoring run is kept", type="integer", default=10,
        category=FEATURES,
    ),
    "mace.num_iters": _D(
        "EM iterations per restart", type="integer", default=50, category=FEATURES,
    ),
    "rooms": _D(
        "Multiplayer rooms at /rooms: live norming sessions, adjudication "
        "huddles and shadowing over a shared event log",
        type="object", category=FEATURES,
    ),
    "rooms.enabled": _D(
        "Register the /rooms surface", type="boolean", default=False, category=FEATURES,
    ),
    "rooms.who_can_create": _D(
        "Who may open a room: any member, or admin only",
        type="string", default="any", category=FEATURES,
    ),
    "rooms.persist_votes": _D(
        "Write a room's final vote into each member's own annotations",
        type="boolean", default=True, category=FEATURES,
    ),
    "rooms.poll_interval_ms": _D(
        "How often clients poll for room events. Clamped to 500-30000",
        type="integer", default=1500, category=FEATURES,
    ),
    "rooms.max_members": _D(
        "Members allowed in one room. Clamped to 2-100",
        type="integer", default=12, category=FEATURES,
    ),
    "rooms.schema": _D(
        "Scheme members vote on. Defaults to the first radio or likert scheme; "
        "with neither present, rooms disable themselves",
        type="string", category=FEATURES,
    ),
    "collab": _D(
        "Live collaborative sessions at /collab: a team labels the same items "
        "together, sharing one answer stored under a team user",
        type="object", category=FEATURES, see_also=("rooms",),
    ),
    "collab.enabled": _D(
        "Register the /collab surface and start configured teams",
        type="boolean", default=False, category=FEATURES,
    ),
    "collab.who_can_create": _D(
        "Who may start a session from the lobby: any signed-in user, or admin only",
        type="string", default="any", category=FEATURES,
    ),
    "collab.max_members": _D(
        "Members allowed in one lobby session. Clamped to 2-50",
        type="integer", default=8, category=FEATURES, minimum=2, maximum=50,
    ),
    "collab.default_mode": _D(
        "follow: members go where the leader goes until they move on their own; "
        "free: no leader, everyone moves independently",
        type="string", default="follow", category=FEATURES,
    ),
    "collab.conflict_policy": _D(
        "What happens when two members change the same thing: lww keeps the "
        "later save and tells the member it replaced; reject keeps the earlier "
        "value, saves the rest of the later save, and shows that member the "
        "teammate's value",
        type="string", default="lww", category=FEATURES,
    ),
    "collab.require_signoff": _D(
        "An item counts as done only when every active member has marked it "
        "ready; any later change to the item clears the marks",
        type="boolean", default=False, category=FEATURES,
    ),
    "collab.blind_first": _D(
        "Members answer each item on their own (stored under their own user) "
        "before the team's shared answer opens; schemes everyone agreed on "
        "start the team answer",
        type="boolean", default=False, category=FEATURES,
    ),
    "collab.sync_view": _D(
        "In follow mode, followers on the leader's item also follow the "
        "leader's scroll position and audio/video playhead",
        type="boolean", default=True, category=FEATURES,
    ),
    "collab.exclude_members_from_solo": _D(
        "Keep a team's items out of its members' own annotation queues, so one "
        "person does not give both a solo and a team answer for an item",
        type="boolean", default=True, category=FEATURES,
    ),
    "collab.transport": _D(
        "poll: pages ask for new events on a timer; sse: the server pushes them "
        "over a held connection (each holds a server thread)",
        type="string", default="poll", category=FEATURES,
    ),
    "collab.poll_interval_ms": _D(
        "How often a visible session page polls for events. Clamped to 250-30000",
        type="integer", default=1000, category=FEATURES, minimum=250, maximum=30000,
    ),
    "collab.hidden_poll_interval_ms": _D(
        "How often a page in a background tab polls. Clamped to 1000-120000",
        type="integer", default=5000, category=FEATURES, minimum=1000, maximum=120000,
    ),
    "collab.sse": _D(
        "Server push limits: max_streams open at once (over it, pages poll) and "
        "max_stream_seconds before a stream is closed and reopened",
        type="object", category=FEATURES,
        example={"max_streams": 3, "max_stream_seconds": 25},
    ),
    "collab.max_items": _D(
        "Most items one session may hold. Clamped to 1-100000",
        type="integer", default=500, category=FEATURES, minimum=1, maximum=100000,
    ),
    "collab.teams": _D(
        "Teams the study sets up: each has an id, members, an optional leader, "
        "items as a list of ids, {count: N} or {group: <batch group>}, and "
        "optional blind_first / require_signoff overrides",
        type="array", category=FEATURES,
        example=[{"id": "red", "members": ["ana", "ben"], "leader": "ana",
                  "items": {"count": 20}}],
    ),
    "pocket": _D(
        "Pocket Mode: the phone-sized annotation surface at /pocket, served as "
        "a PWA with an offline queue",
        type="object", category=FEATURES,
    ),
    "pocket.enabled": _D(
        "Register the /pocket surface", type="boolean", default=False, category=FEATURES,
    ),
    "pocket.batch_size": _D(
        "Items per batch request, which is also the offline queue depth. "
        "Clamped to 1-200",
        type="integer", default=25, category=FEATURES,
    ),
    "pocket.auto_redirect": _D(
        "Send phones and tablets that open /annotate to /pocket, when every "
        "scheme in the task is touch-capable. `?desktop=1` opts back out",
        type="boolean", default=True, category=FEATURES,
    ),
    "truth_serum": _D(
        "Surprisingly-popular scoring. Each annotator also predicts how many "
        "others will pick the same label, and an answer that beats its own "
        "predicted popularity wins over the majority",
        type="object", category=FEATURES,
    ),
    "truth_serum.enabled": _D(
        "Ask the prediction question", type="boolean", default=False, category=FEATURES,
    ),
    "truth_serum.schema": _D(
        "Scheme whose labels get popularity predictions. Defaults to the first "
        "radio scheme; with none, predictions stay inactive",
        type="string", category=FEATURES,
    ),
    "truth_serum.question": _D(
        "Prompt shown above the prediction slider",
        type="string", category=FEATURES,
        example="What percentage of other annotators will choose the same label as you?",
    ),
    "truth_serum.min_annotators": _D(
        "Predictions needed on an item before a surprisingly-popular verdict is "
        "computed. Values below 2 are raised to 2",
        type="integer", default=3, category=FEATURES,
    ),
    "thinkaloud": _D(
        "Think-aloud mode: local speech-to-text over spoken rationales, plus "
        "rule-based detection of spoken label phrases",
        type="object", category=FEATURES,
    ),
    "thinkaloud.enabled": _D(
        "Record and transcribe rationales", type="boolean", default=False,
        category=FEATURES,
    ),
    "thinkaloud.schema": _D(
        "Scheme whose labels may be committed by voice. Defaults to the first "
        "radio scheme",
        type="string", category=FEATURES,
    ),
    "thinkaloud.stt": _D(
        "Speech-to-text backend: faster_whisper (local), mock (tests), or auto",
        type="string", default="auto", category=FEATURES,
    ),
    "thinkaloud.model": _D(
        "Whisper model size for the faster_whisper backend",
        type="string", default="tiny.en", category=FEATURES,
    ),
    "thinkaloud.chunk_seconds": _D(
        "Recorder restart interval. Each chunk is a complete audio file so it "
        "can be decoded on its own. Clamped to 2-30",
        type="integer", default=6, category=FEATURES,
    ),
    "thinkaloud.stems": _D(
        "Override the accepted label-phrase stem patterns",
        type="array", category=FEATURES,
    ),
    "thinkaloud.fillers": _D(
        "Filler lexicon behind the hesitation signal",
        type="array", category=FEATURES, example=["um", "uh", "hmm"],
    ),
    "thinkaloud.require_spoken_label": _D(
        "Nudge on Next when no label was committed by voice",
        type="boolean", default=True, category=FEATURES,
    ),
    "thinkaloud.language": _D(
        "Language hint passed to Whisper", type="string", default="en", category=FEATURES,
    ),
    "math": _D(
        "Render LaTeX math ($...$, $$...$$, \\(...\\), \\[...\\]) in item text, "
        "display fields and process_reward / trajectory_eval steps with KaTeX. "
        "Span targets are left as source",
        type="object", category=UI, see_also=("instance_display",),
        example={"enabled": True},
    ),
    "math.enabled": _D(
        "Turn math rendering on. Off by default, so text with dollar signs is "
        "unchanged unless a project asks for it",
        type="boolean", default=False, category=UI,
    ),
    "math.delimiters": _D(
        "Which delimiters start math: any of $$, $, \\(, \\[. Drop $ for text "
        "with prices in it",
        type="array", default=["$$", "$", "\\(", "\\["], category=UI,
        example=["$$", "\\(", "\\["],
    ),
    "math.fields": _D(
        "instance_display field keys to render. Default: every field that is "
        "not a span target",
        type="array", category=UI, example=["problem", "solution"],
    ),
    "math.macros": _D(
        "KaTeX macros available in every expression, as name -> expansion",
        type="object", default={}, category=UI,
        example={"\\R": "\\mathbb{R}"},
    ),
    "keystroke_logging": _D(
        "Content-blind typing dynamics on free-text fields -- when someone "
        "pauses, revises or pastes, never which keys -- and the "
        "composed/transcribed/pasted detection built on them",
        type="object", category=FEATURES, see_also=("annotation_telemetry",),
    ),
    "keystroke_logging.enabled": _D(
        "Record typing dynamics. Off by default: it records how annotators "
        "produce free text, so it is opt-in rather than something a project "
        "acquires by upgrading Potato",
        type="boolean", default=False, category=FEATURES,
    ),
    "keystroke_logging.fidelity": _D(
        "How much is kept: off, summary (per-response statistics only), or "
        "events (raw streams as well)",
        type="string", default="events", category=FEATURES,
    ),
    "keystroke_logging.include_schemas": _D(
        "Schemes to record. Empty means every free-text field",
        type="array", default=[], category=FEATURES,
    ),
    "keystroke_logging.exclude_schemas": _D(
        "Schemes to leave alone", type="array", default=[], category=FEATURES,
    ),
    "keystroke_logging.store_events": _D(
        "Write raw event streams to the typing store. Does nothing at summary "
        "fidelity, which the loader warns about",
        type="boolean", default=True, category=FEATURES,
    ),
    "keystroke_logging.classify_paste_source": _D(
        "Try to tell a paste from outside the page from one that only moved "
        "text within it",
        type="boolean", default=True, category=FEATURES,
    ),
    "keystroke_logging.idle_session_ms": _D(
        "Gap that ends one typing session and starts the next",
        type="integer", default=30000, category=FEATURES,
    ),
    "keystroke_logging.flush_interval_ms": _D(
        "How often the browser posts its buffered events",
        type="integer", default=5000, category=FEATURES,
    ),
    "keystroke_logging.pause_thresholds_ms": _D(
        "Pause buckets the summary counts against. Must be positive integers",
        type="array", default=[500, 1000, 2000, 5000, 10000], category=FEATURES,
    ),
    "keystroke_logging.disclose_to_annotators": _D(
        "Show the recording notice. Turning it off collects typing dynamics "
        "silently, which your consent documents and ethics approval have to cover",
        type="boolean", default=True, category=FEATURES,
    ),
    "keystroke_logging.disclosure_text": _D(
        "Replace the default notice. Must be non-empty; omit it to keep the default",
        type="string", category=FEATURES,
    ),
    "keystroke_logging.phases": _D(
        "Record only on these phases: phase types (consent, prestudy, "
        "instructions, training, annotation, poststudy) or phase names from "
        "`phases.order`. Elsewhere the script is not loaded and the server "
        "drops its posts. Omit it to record on every page. The recording "
        "notice stays on every page",
        type="array", category=FEATURES, see_also=("phases",),
    ),
    "keystroke_logging.detection": _D(
        "Rule-based flags: `enabled`, `calibrate`, `on_external_insert` "
        "(allow, warn, block or flag) and `thresholds`. Thresholds are scored "
        "server-side and withheld from the browser, which would otherwise tell "
        "an annotator exactly how slowly to paste to stay under the flag",
        type="object", category=FEATURES,
    ),
    "annotation_telemetry": _D(
        "The drawing-process analogue of keystroke_logging: content-blind "
        "telemetry on geometry schemas -- when someone draws, zooms, revises "
        "and accepts AI suggestions, never what or where -- and the "
        "rubber-stamping screening built on it",
        type="object", category=FEATURES, see_also=("keystroke_logging",),
    ),
    "annotation_telemetry.enabled": _D(
        "Record drawing dynamics", type="boolean", default=False, category=FEATURES,
    ),
    "annotation_telemetry.fidelity": _D(
        "How much is kept: off, summary (per-annotation statistics only), or "
        "events (raw streams as well)",
        type="string", default="events", category=FEATURES,
    ),
    "annotation_telemetry.include_schemas": _D(
        "Schemes to record. Empty means every geometry schema",
        type="array", default=[], category=FEATURES,
    ),
    "annotation_telemetry.exclude_schemas": _D(
        "Schemes to leave alone", type="array", default=[], category=FEATURES,
    ),
    "annotation_telemetry.store_events": _D(
        "Write raw event streams. Does nothing at summary fidelity",
        type="boolean", default=True, category=FEATURES,
    ),
    "annotation_telemetry.idle_ms": _D(
        "Gap above which the annotator is charged to idle rather than active "
        "time. Two minutes rather than something tighter, because studying a "
        "hard image is real work that produces no events at all",
        type="integer", default=120000, category=FEATURES,
    ),
    "annotation_telemetry.flush_interval_ms": _D(
        "How often the browser posts its buffered events",
        type="integer", default=10000, category=FEATURES,
    ),
    "annotation_telemetry.disclose_to_annotators": _D(
        "Show the recording notice", type="boolean", default=True, category=FEATURES,
    ),
    "annotation_telemetry.disclosure_text": _D(
        "Replace the default notice", type="string", category=FEATURES,
    ),
    "annotation_telemetry.phases": _D(
        "Record only on these phases: phase types (consent, prestudy, "
        "instructions, training, annotation, poststudy) or phase names from "
        "`phases.order`. Elsewhere the script is not loaded and the server "
        "drops its posts. Omit it to record on every page. The recording "
        "notice stays on every page",
        type="array", category=FEATURES, see_also=("phases",),
    ),
    "annotation_telemetry.detection": _D(
        "Rubber-stamping detection: `enabled`, `calibrate` and `thresholds`",
        type="object", category=FEATURES,
    ),
    "conditions": _D(
        "Between-subjects conditions. Each participant is assigned one cell "
        "(one level of every factor) on arrival and keeps it. Page `show_when` "
        "rules and question `display_logic` can test `condition.<factor>`",
        type="object", category=ASSIGN, see_also=("phases",),
    ),
    "conditions.factors": _D(
        "Factor name to list of levels, e.g. `{feedback: [none, immediate]}`. "
        "Several factors form a full factorial design unless `cells` lists a subset",
        type="object", category=ASSIGN,
    ),
    "conditions.assignment": _D(
        "How a cell is chosen: `balanced` (fewest participants, by weight), "
        "`random` (seeded per participant) or `round_robin` (arrival order)",
        type="string", default="balanced", category=ASSIGN,
    ),
    "conditions.balance_on": _D(
        "What `balanced` counts: everyone `assigned`, or participants who "
        "`completed` without being screened out plus those still in progress "
        "(see in_progress_minutes), so dropouts are replaced",
        type="string", default="assigned", category=ASSIGN,
    ),
    "conditions.in_progress_minutes": _D(
        "With `balance_on: completed`, how long after assignment or last "
        "activity an unfinished participant still counts toward their cell. "
        "0 counts finishers only",
        type="number", default=60, category=ASSIGN, minimum=0,
    ),
    "conditions.max_per_cell": _D(
        "Skip a cell once it has this many participants. When every cell is "
        "full, the least-filled one is still assigned and a warning is logged",
        type="integer", category=ASSIGN, minimum=1,
    ),
    "conditions.cells": _D(
        "Explicit cells (a subset of the full factorial), each a mapping of "
        "factor to level with an optional `weight`",
        type="array", category=ASSIGN,
    ),
    "trial_timing": _D(
        "Run each annotation item as a timed trial: fixation, stimulus "
        "duration, response deadline and keys mapped to labels, with the "
        "reaction time measured from the frame the stimulus appeared. For "
        "frame-critical or auditory paradigms use a `type: jspsych` phase",
        type="object", category=FEATURES, see_also=("phases",),
    ),
    "trial_timing.enabled": _D(
        "Turn timed trials on", type="boolean", default=False, category=FEATURES,
    ),
    "trial_timing.fixation_ms": _D(
        "Fixation cross before each stimulus, in ms. 0 for none",
        type="integer", default=0, category=FEATURES, minimum=0,
    ),
    "trial_timing.fixation_symbol": _D(
        "What the fixation shows", type="string", default="+", category=FEATURES,
    ),
    "trial_timing.stimulus_duration_ms": _D(
        "Hide the stimulus after this many ms. Omit to keep it up until the response",
        type="integer", category=FEATURES, minimum=1,
    ),
    "trial_timing.trial_duration_ms": _D(
        "Response deadline in ms from onset. A trial that runs out is recorded "
        "as a timeout and the item advances with no answer. Omit for no deadline",
        type="integer", category=FEATURES, minimum=1,
    ),
    "trial_timing.iti_ms": _D(
        "Minimum blank interval between one response and the next fixation, in ms. "
        "Page loading counts toward it",
        type="integer", default=0, category=FEATURES, minimum=0,
    ),
    "trial_timing.response": _D(
        "`schema` (a radio or likert scheme), `keys` (key to label, e.g. "
        "`{f: word, j: nonword}`) and `allow_mouse`",
        type="object", category=FEATURES,
    ),
    "trial_timing.item_overrides": _D(
        "Per-item timing read from item fields, e.g. `{stimulus_duration_ms: soa_ms}`",
        type="object", category=FEATURES,
    ),
    "trial_timing.disable_back_navigation": _D(
        "Hide Previous during a timed task, so no stimulus is shown twice",
        type="boolean", default=True, category=FEATURES,
    ),
    "trial_timing.show_response_options": _D(
        "Show the scheme's options during the trial. Defaults to true only "
        "when `response.allow_mouse` is on",
        type="boolean", category=FEATURES,
    ),
    "trial_timing.presentation": _D(
        "Show the item's text one region at a time and record each region's "
        "reading time: `mode` (moving_window, centered, cumulative or maze), "
        "`field`, `region_separator`, `advance_key`, `question_field`, and for "
        "the maze `distractor_field`, `maze_keys` and `on_error`. With it, "
        "`response` (the comprehension question) is optional",
        type="object", category=FEATURES,
    ),
    "authenticity": _D(
        "Page-level, content-blind authenticity paradata on every task type: "
        "leaving the page, copying the item, pasting text that did not come "
        "from the page, a narrowed window, and automation signals. Counts and "
        "durations only -- copied and pasted text never leaves the browser",
        type="object", category=FEATURES,
        see_also=("keystroke_logging", "interaction_tracking"),
    ),
    "authenticity.enabled": _D(
        "Record authenticity paradata", type="boolean", default=False,
        category=FEATURES,
    ),
    "authenticity.flush_interval_ms": _D(
        "How often the browser posts the current item's running totals",
        type="integer", default=10000, category=FEATURES,
    ),
    "authenticity.min_away_ms": _D(
        "Absences from the page shorter than this are not counted",
        type="integer", default=1000, category=FEATURES,
    ),
    "authenticity.track_pointer": _D(
        "Record pointer movement totals and clicks that land with no movement "
        "in between. false removes the pointermove listener",
        type="boolean", default=True, category=FEATURES,
    ),
    "authenticity.disclose_to_annotators": _D(
        "Show the recording notice", type="boolean", default=True, category=FEATURES,
    ),
    "authenticity.disclosure_text": _D(
        "Replace the default notice with your own wording",
        type="string", category=FEATURES,
    ),
    "authenticity.phases": _D(
        "Record only on these phases: phase types (consent, prestudy, "
        "instructions, training, annotation, poststudy) or phase names from "
        "`phases.order`. Elsewhere the script is not loaded and the server "
        "drops its posts. Omit it to record on every page. The recording "
        "notice stays on every page",
        type="array", category=FEATURES, see_also=("phases",),
    ),
    "authenticity.detection": _D(
        "Server-side flags: `enabled` and `thresholds` (keys such as "
        "`away_from_task.min_events`, `copy_then_away.min_away_ms`). "
        "Thresholds are never sent to the browser",
        type="object", category=FEATURES,
    ),
    "interaction_tracking": _D(
        "The general behavioural tracker (clicks, focus, scroll, shortcut "
        "keys) that feeds the admin Behavioral tab. On by default",
        type="object", category=FEATURES, see_also=("authenticity",),
    ),
    "interaction_tracking.enabled": _D(
        "Record the click, focus, scroll and key stream. When false, item "
        "loads, saves, navigation and an activity mark with no target or "
        "detail are still "
        "recorded, so time per item (Throughput tab, adjudication, dashboard) "
        "keeps working. AI-assistant usage and the annotation change trail are "
        "recorded either way",
        type="boolean", default=True, category=FEATURES,
    ),
    "interaction_tracking.disclose_to_annotators": _D(
        "Show a notice that page interaction is recorded",
        type="boolean", default=False, category=FEATURES,
    ),
    "interaction_tracking.disclosure_text": _D(
        "Replace the default notice with your own wording",
        type="string", category=FEATURES,
    ),
    "interaction_tracking.phases": _D(
        "Record only on these phases: phase types (consent, prestudy, "
        "instructions, training, annotation, poststudy) or phase names from "
        "`phases.order`. Elsewhere items keep only the timing marks, as with "
        "`enabled: false`, so time per item still works, and consent and "
        "survey pages keep nothing. Omit it to record on every page. The "
        "recording notice stays on every page",
        type="array", category=FEATURES, see_also=("phases",),
    ),
    "annotator_dashboard": _D(
        "Read-only progress page at /progress. Shows project totals and the "
        "requesting annotator's own stats, never another annotator's identity. "
        "A bare `true` is accepted as shorthand for `{enabled: true}`",
        type="boolean|object", default=False, category=FEATURES,
    ),
    "annotator_dashboard.enabled": _D(
        "Serve /progress", type="boolean", default=False, category=FEATURES,
    ),
    "annotator_dashboard.show_project_progress": _D(
        "Show project-wide totals", type="boolean", default=True, category=FEATURES,
    ),
    "annotator_dashboard.show_personal_progress": _D(
        "Show the requesting annotator's own counts",
        type="boolean", default=True, category=FEATURES,
    ),
    "annotator_dashboard.show_active_annotators": _D(
        "Show how many annotators are currently active",
        type="boolean", default=False, category=FEATURES,
    ),
    "category_assignment": _D(
        "Route items to annotators by the item's category, optionally gated on "
        "a qualification the annotator earned in training",
        type="object", category=FEATURES,
        see_also=("item_properties.category_key", "assignment_strategy"),
    ),
    "category_assignment.enabled": _D(
        "Turn category routing on. Also gates the qualification scoring that "
        "runs when someone finishes training",
        type="boolean", default=False, category=FEATURES,
    ),
    "category_assignment.category_key": _D(
        "Item field holding the category. Must be a non-empty string",
        type="string", category=FEATURES, example="topic",
    ),
    "category_assignment.qualification": _D(
        "How training performance becomes a per-category qualification: "
        "`threshold` (0-1, default 0.7) and `min_questions` (default 1). "
        "Scores come from the training phase only; `source` and "
        "`combine_method` are accepted for older configs, not used, and "
        "logged as such",
        type="object", category=FEATURES, see_also=("training",),
    ),
    "category_assignment.fallback": _D(
        "What an annotator with no matching qualification is given",
        type="string", default="uncategorized", category=FEATURES,
    ),
    "category_assignment.dynamic": _D(
        "Probabilistic expertise routing, which learns who is good at what from "
        "agreement instead of a fixed qualification. Carries its own `enabled`",
        type="object", category=FEATURES,
    ),
    "category_assignment.dynamic.enabled": _D(
        "Turn expertise routing on. Starts a background worker that scores "
        "annotations against consensus",
        type="boolean", default=False, category=FEATURES,
    ),
    "category_assignment.dynamic.min_annotations_for_consensus": _D(
        "How many annotators must have answered an item before it is used to "
        "score anyone. Below this the item is skipped, not counted as agreement",
        type="integer", default=2, category=FEATURES,
    ),
    "category_assignment.dynamic.agreement_method": _D(
        "How consensus is decided: `majority_vote`, `super_majority` (two "
        "thirds) or `unanimous`",
        type="string", default="majority_vote", category=FEATURES,
    ),
    "category_assignment.dynamic.learning_rate": _D(
        "How far one agreement or disagreement moves a score, as an "
        "exponential moving average. Scores start at the neutral 0.5",
        type="number", default=0.1, category=FEATURES,
    ),
    "category_assignment.dynamic.update_interval_seconds": _D(
        "Seconds between scoring passes. The default is the difference between "
        "routing that responds within a session and routing that does not",
        type="integer", default=60, category=FEATURES,
    ),
    "category_assignment.dynamic.base_probability": _D(
        "Floor on the routing probability of any category, so an annotator who "
        "scores badly in one is still sent some of it",
        type="number", default=0.1, category=FEATURES,
    ),
    "diversity_ordering": _D(
        "Embed and cluster the corpus, then serve items round-robin across "
        "clusters so an annotator sees the range of the data early",
        type="object", category=FEATURES, see_also=("assignment_strategy",),
    ),
    "diversity_ordering.enabled": _D(
        "Turn diversity ordering on. assignment_strategy: diversity_clustering "
        "turns it on regardless",
        type="boolean", default=False, category=FEATURES,
    ),
    "diversity_ordering.model_name": _D(
        "Sentence-transformer model used for the embeddings",
        type="string", default="all-MiniLM-L6-v2", category=FEATURES,
    ),
    "diversity_ordering.num_clusters": _D(
        "Clusters to build, when auto_clusters is off",
        type="integer", default=10, category=FEATURES,
    ),
    "diversity_ordering.items_per_cluster": _D(
        "Target items per cluster used to size an automatic k",
        type="integer", default=20, category=FEATURES,
    ),
    "diversity_ordering.auto_clusters": _D(
        "Pick the cluster count from the corpus size instead of num_clusters",
        type="boolean", default=True, category=FEATURES,
    ),
    "diversity_ordering.prefill_count": _D(
        "How many items are ordered ahead of the annotator",
        type="integer", default=100, category=FEATURES,
    ),
    "diversity_ordering.batch_size": _D(
        "Embedding batch size", type="integer", default=32, category=FEATURES,
    ),
    "diversity_ordering.recluster_threshold": _D(
        "Fractional corpus growth that triggers a recluster",
        type="number", default=1.0, category=FEATURES,
    ),
    "diversity_ordering.preserve_visited": _D(
        "Keep an item in its place in the order once it has been seen",
        type="boolean", default=True, category=FEATURES,
    ),
    "diversity_ordering.trigger_ai_prefetch": _D(
        "Warm AI suggestions for the items about to be served",
        type="boolean", default=True, category=FEATURES, see_also=("ai_support",),
    ),
    "diversity_ordering.cache_dir": _D(
        "Where computed embeddings are cached", type="string", category=FEATURES,
    ),
    "embedding_visualization": _D(
        "2D embedding scatter of the corpus on the admin dashboard, coloured by "
        "label",
        type="object", category=FEATURES, see_also=("embeddings",),
    ),
    "embedding_visualization.enabled": _D(
        "Compute and serve the plot", type="boolean", default=False, category=FEATURES,
    ),
    "embedding_visualization.sample_size": _D(
        "Items sampled into the plot", type="integer", category=FEATURES,
    ),
    "embedding_visualization.include_all_annotated": _D(
        "Always include annotated items, on top of the sample",
        type="boolean", category=FEATURES,
    ),
    "embedding_visualization.embedding_model": _D(
        "Text embedding model", type="string", category=FEATURES,
    ),
    "embedding_visualization.image_embedding_model": _D(
        "Image embedding model, for image tasks", type="string", category=FEATURES,
    ),
    "embedding_visualization.umap": _D(
        "UMAP projection parameters", type="object", category=FEATURES,
    ),
    "embedding_visualization.label_source": _D(
        "Which label colours the points: mace or majority",
        type="string", default="mace", category=FEATURES, see_also=("mace",),
    ),
    "embeddings": _D(
        "The project-wide embedder shared by the corpus map, diversity ordering "
        "and duplicate detection. `backend` (auto by default), plus `model`, "
        "`source_field`, `cache_dir`, `media_root`; anything else is passed "
        "through to the backend. A custom backend needs `entrypoint` "
        "('module.path:callable') or `endpoint` (an HTTP URL)",
        type="object", category=FEATURES,
        see_also=("corpus_map", "diversity_ordering"),
    ),
    "bws_config": _D(
        "Best-worst scaling. Builds the tuples annotators compare and scores the "
        "results into a ranking. Its presence is what enables BWS",
        type="object", category=FEATURES, see_also=("ibws_config",),
    ),
    "bws_config.tuple_size": _D(
        "Items shown per comparison", type="integer", category=FEATURES, example=4,
    ),
    "bws_config.num_tuples": _D(
        "Tuples generated in total, or null to derive the count from "
        "min_item_appearances",
        type="any", category=FEATURES, see_also=("bws_config.min_item_appearances",),
    ),
    "bws_config.min_item_appearances": _D(
        "Times each item must appear across the tuples",
        type="integer", category=FEATURES,
    ),
    "bws_config.seed": _D(
        "Seed for tuple generation, so a design can be reproduced",
        type="integer", category=FEATURES, see_also=("random_seed",),
    ),
    "bws_config.scoring": _D(
        "Scoring block; `method` selects the estimator (counting by default)",
        type="object", category=FEATURES,
    ),
    "ibws_config": _D(
        "Iterative best-worst scaling: re-generates tuples each round, "
        "concentrating comparisons where the ranking is still uncertain",
        type="object", category=FEATURES, see_also=("bws_config",),
    ),
    "ibws_config.tuple_size": _D(
        "Items shown per comparison", type="integer", category=FEATURES,
    ),
    "ibws_config.max_rounds": _D(
        "Rounds before the process stops, or null to run until every bucket is "
        "terminal",
        type="any", category=FEATURES,
    ),
    "ibws_config.tuples_per_item_per_round": _D(
        "How often each item is compared in one round",
        type="integer", category=FEATURES,
    ),
    "ibws_config.scoring_method": _D(
        "Estimator used to turn comparisons into scores",
        type="string", category=FEATURES,
    ),
    "ibws_config.seed": _D(
        "Seed for tuple generation", type="integer", category=FEATURES,
    ),
    "boundary_probing": _D(
        "Boundary Lab. After a label is chosen, shows counterfactual edits of "
        "the item and asks whether they flip it -- which maps the decision "
        "boundary and exports as a contrast set",
        type="object", category=FEATURES,
    ),
    "boundary_probing.enabled": _D(
        "Show probes", type="boolean", default=False, category=FEATURES,
    ),
    "boundary_probing.schema": _D(
        "Scheme whose labels are probed. Defaults to the first radio scheme",
        type="string", category=FEATURES,
    ),
    "boundary_probing.probes_per_item": _D(
        "Probes per (instance, label), counting the invariance probe",
        type="integer", default=3, category=FEATURES,
    ),
    "boundary_probing.include_invariance": _D(
        "Include a meaning-preserving paraphrase probe. A paraphrase that flips "
        "the label is the quality-control signal this exists to catch",
        type="boolean", default=True, category=FEATURES,
    ),
    "boundary_probing.sources": _D(
        "Ordered generation tiers -- precomputed, llm, rules. Earlier tiers win "
        "and later ones fill the remaining slots",
        type="array", default=["precomputed", "llm", "rules"], category=FEATURES,
    ),
    "boundary_probing.precomputed_key": _D(
        "Item field holding precomputed counterfactuals, a list of "
        "`{text, kind: flip|invariance}`",
        type="string", default="counterfactuals", category=FEATURES,
    ),
    "boundary_probing.rationale_on_flip": _D(
        "Ask for a short written reason when the annotator says a probe flips "
        "their label",
        type="boolean", default=True, category=FEATURES,
    ),
    "boundary_probing.debounce_ms": _D(
        "Delay between choosing a label and fetching probes",
        type="integer", default=900, category=FEATURES,
    ),
    "boundary_probing.ai_support": _D(
        "Endpoint override for the llm tier; falls back to the global ai_support "
        "block",
        type="object", category=FEATURES, see_also=("ai_support",),
    ),
    "consensus_aggregation": _D(
        "Parameters of the `consensus` export: vote fractions per answer, point "
        "clusters and consensus boxes across annotators",
        type="object", category=PUBLISHING, see_also=("export_annotation_format",),
    ),
    "consensus_aggregation.agreement_threshold": _D(
        "Share of classifiers the top answer needs for an item to be marked "
        "retired; for multiselect, each option must be ticked or left unticked "
        "by at least this share",
        type="number", default=0.8, category=PUBLISHING, maximum=1,
    ),
    "consensus_aggregation.min_classifiers": _D(
        "Items with fewer classifiers than this are marked needs_review",
        type="integer", default=2, category=PUBLISHING, minimum=1,
    ),
    "consensus_aggregation.schemes": _D(
        "Scheme names to aggregate; default every radio, select, likert, "
        "multiselect, slider, number and image_annotation scheme",
        type="array", category=PUBLISHING, example=["T0", "T1"],
    ),
    "consensus_aggregation.points": _D(
        "DBSCAN parameters for clustering image_annotation points",
        type="object", category=PUBLISHING,
    ),
    "consensus_aggregation.points.eps": _D(
        "Neighbourhood radius for point clustering, in the unit eps_unit names",
        type="number", default=0.02, category=PUBLISHING,
    ),
    "consensus_aggregation.points.eps_unit": _D(
        "`fraction` (x as a share of the width, y of the height) or `pixels` "
        "(needs the image size)",
        type="string", default="fraction", category=PUBLISHING, example="pixels",
    ),
    "consensus_aggregation.points.min_samples": _D(
        "Points within eps (the point itself included) needed to form a cluster",
        type="integer", default=2, category=PUBLISHING, minimum=1,
    ),
    "consensus_aggregation.boxes": _D(
        "Parameters for grouping bounding boxes across annotators",
        type="object", category=PUBLISHING,
    ),
    "consensus_aggregation.boxes.iou_threshold": _D(
        "Least IoU between any two boxes in one consensus group",
        type="number", default=0.5, category=PUBLISHING, maximum=1,
    ),
    "corpus_map": _D(
        "Multi-document corpus map: embed, cluster, project with UMAP and build "
        "a KNN graph, then give annotators a 2D navigation surface at /corpus. "
        "The heavy compute is lazy and never runs at boot",
        type="object", category=FEATURES, see_also=("embeddings",),
    ),
    "corpus_map.enabled": _D(
        "Register the corpus map", type="boolean", default=False, category=FEATURES,
    ),
    "corpus_map.build_on_start": _D(
        "Build the map as soon as items load, rather than on first request",
        type="boolean", default=True, category=FEATURES,
    ),
    "corpus_map.embedding_model": _D(
        "Model used to embed documents",
        type="string", default="all-MiniLM-L6-v2", category=FEATURES,
    ),
    "corpus_map.clustering": _D(
        "Clustering parameters", type="object", category=FEATURES,
    ),
    "corpus_map.umap": _D("UMAP projection parameters", type="object", category=FEATURES),
    "corpus_map.knn": _D(
        "Neighbour-graph parameters; `k` defaults to 10",
        type="object", category=FEATURES,
    ),
    "corpus_map.cluster_labeling": _D(
        "How clusters get their human-readable names",
        type="object", category=FEATURES,
    ),
    "corpus_map.sample_size": _D(
        "Documents sampled into the map", type="integer", category=FEATURES,
    ),
    "event_template": _D(
        "Cross-document event registry: admin-defined slots that annotators "
        "fill with evidence drawn from many documents",
        type="object", category=FEATURES, see_also=("corpus_map",),
    ),
    "event_template.enabled": _D(
        "Register the event surface", type="boolean", default=False, category=FEATURES,
    ),
    "event_template.name": _D(
        "Name of the template, shown in the UI",
        type="string", default="event_template", category=FEATURES,
    ),
    "event_template.allow_annotator_create": _D(
        "Let annotators create new events, not only fill existing ones",
        type="boolean", default=True, category=FEATURES,
    ),
    "event_template.seed_events": _D(
        "Events to pre-create when the registry is first written. Either the "
        "events themselves or a path to a JSON file of them. Seeding is "
        "id-idempotent, so an existing event is never clobbered",
        type="array|string", category=FEATURES,
    ),
    "event_template.slots": _D(
        "The slots each event carries", type="array", category=FEATURES,
    ),
    "analytics": _D(
        "Cost and latency analytics over ingested traces: optional per-model "
        "pricing, and the thresholds that raise a regression alert",
        type="object", category=FEATURES, see_also=("trace_ingestion",),
    ),
    "analytics.pricing": _D(
        "Per-model token pricing used to turn token counts into money: "
        "{model: {in, out}} in dollars per 1,000 input and output tokens, "
        "with an optional 'default' entry for models not listed",
        type="object", category=FEATURES,
    ),
    "analytics.thresholds": _D(
        "Fractional increases that trip an alert: cost_per_trace (0.5), "
        "avg_latency_ms (0.3), and error_rate as absolute percentage points (0.05)",
        type="object", category=FEATURES,
    ),

    # ------------------------------------------------- workflow and phases --
    "machine_annotators": _D(
        "Declare raters that are tools or models rather than people, so "
        "agreement, adjudication and the IRT engine can separate them from "
        "human annotators instead of counting them as people",
        type="object", category=QC,
        see_also=("adjudication", "psychometrics", "agreement_metrics"),
    ),
    "machine_annotators.enabled": _D(
        "Read the roster and record declared participants as machines",
        type="boolean", default=False, category=QC,
    ),
    "machine_annotators.require_declaration": _D(
        "Refuse annotations from an undeclared machine. Off by default, and "
        "turning it on adds a check to the login routes",
        type="boolean", default=False, category=QC,
    ),
    "machine_annotators.phases": _D(
        "Which phase pages machine annotators go through. By default they "
        "see every page a person sees and are graded in training. Set "
        "consent, prestudy, instructions, training or poststudy to false to "
        "skip that phase for machines; use show_when on participant.kind to "
        "add pages only machines (or only people) see",
        type="object", category=QC, see_also=("phases",),
        example={"consent": False, "instructions": False, "training": True},
    ),
    "machine_annotators.annotators": _D(
        "One entry per machine rater: `id` (the user id it annotates under), "
        "`kind` (tool or llm), and optionally `tool`, `model`, "
        "`endpoint_type`, `version`, `database_version` and `run_date`. The "
        "version fields are what let a later re-run be told apart from a "
        "reference database that changed underneath it. With mcp.enabled a "
        "declared id is reserved: no web sign-in may use it unless the entry "
        "sets `web_login: true`, which the simulator's llm and agent "
        "strategies need. `web_login: false` reserves it in any study. "
        "`predictions_file` (a JSON or JSON Lines file under task_dir) loads "
        "the rater's answers at every boot; rows may name an `annotator`, so "
        "one file can hold a whole panel",
        type="array", category=QC,
        example=[{"id": "prokka", "kind": "tool", "version": "1.14.6",
                  "database_version": "2023-05", "run_date": "2024-11-03"}],
    ),
    "triage": _D(
        "Rank items by a priority signal so failures, thumbs-down feedback and "
        "low scores get annotated first. Scoring runs as items are added, so it "
        "covers traces ingested at runtime as well as loaded files",
        type="object", category=WORKFLOW, see_also=("assignment_strategy",),
    ),
    "triage.enabled": _D(
        "Score items into a priority", type="boolean", default=False, category=WORKFLOW,
    ),
    "triage.order": _D(
        "Queue direction: desc serves the highest priority first",
        type="string", default="desc", category=WORKFLOW,
    ),
    "triage.default_priority": _D(
        "Priority given to items no rule matched",
        type="number", default=0, category=WORKFLOW,
    ),
    "triage.show_badge": _D(
        "Show the matching rule's badge on the item",
        type="boolean", default=True, category=WORKFLOW,
    ),
    "triage.signal_field": _D(
        "Item field read as a numeric priority when no rule matches",
        type="string", category=WORKFLOW, example="score",
    ),
    "triage.invert_signal": _D(
        "Negate signal_field, for scores where lower is worse",
        type="boolean", default=False, category=WORKFLOW,
    ),
    "triage.rules": _D(
        "Rules of `when` (the shared condition grammar) plus priority and an "
        "optional badge; the highest-priority match wins. Leaving both this and "
        "signal_field unset installs built-in rules for errored agents, "
        "thumbs-down feedback and scores below 0.5",
        type="array", category=WORKFLOW,
    ),
    "review_mode": _D(
        "Hotkey review queue. Once the current item is complete the page moves "
        "on by itself, which turns keyboard-labelled schemes into press-key-"
        "and-advance",
        type="object", category=WORKFLOW,
    ),
    "review_mode.enabled": _D(
        "Turn review mode on", type="boolean", default=False, category=WORKFLOW,
    ),
    "review_mode.auto_advance": _D(
        "Advance without being asked. Set false to keep review mode on but "
        "navigate by hand",
        type="boolean", default=True, category=WORKFLOW,
    ),
    "review_mode.advance_on": _D(
        "What counts as complete: `complete` (every scheme on the page has a "
        "value) or `required` (the required-validated ones do)",
        type="string", default="complete", category=WORKFLOW,
        see_also=("require_fully_annotated",),
    ),
    "review_mode.delay_ms": _D(
        "Pause between completion and advancing",
        type="integer", default=350, category=WORKFLOW,
    ),
    "review_workflow": _D(
        "Reviewer routing and the kanban board at /admin/review. Keeps its own "
        "state per instance (pending, in_review, needs_second, adjudication, "
        "done) alongside the annotations",
        type="object", category=WORKFLOW, see_also=("adjudication",),
    ),
    "review_workflow.enabled": _D(
        "Register the review board", type="boolean", default=False, category=WORKFLOW,
    ),
    "review_workflow.reviewers": _D(
        "Reviewer pool that round-robin rules draw from",
        type="array", category=WORKFLOW,
    ),
    "review_workflow.auto_enroll": _D(
        "Enroll every loaded instance at startup. Set false to enroll by hand",
        type="boolean", default=True, category=WORKFLOW,
    ),
    "review_workflow.routing": _D(
        "First-match rules of `when` (the shared condition grammar) plus "
        "`state`, `priority`, and either `assign_to` or `round_robin`",
        type="array", category=WORKFLOW,
    ),
    "prestudy": _D(
        "Legacy pre-study screening block. Not read, and named at boot if "
        "set; add a phase with `type: prestudy` under `phases`",
        type="object", category=WORKFLOW, see_also=("phases",),
    ),

    # ---------------------------------------------- assignment and sessions --
    "per_annotator_quota": _D(
        "Per-annotator workload caps: `default`, plus `by_user` and "
        "`by_user_role` overrides. Any other sub-key is rejected at load rather "
        "than ignored",
        type="object", category=ASSIGN,
        see_also=("max_annotations_per_user", "user_roles"),
    ),
    "scheme_sets": _D(
        "Named, reusable lists of annotation schemes. A batch_assignment group "
        "names one in its `schemes` key to give that cohort its own questions",
        type="object", category=ASSIGN,
        see_also=("batch_assignment", "annotation_schemes"),
    ),
    "sessions": _D(
        "Group items into sessions by session_id or thread_id and score the "
        "whole session at /sessions. Schemes opt in with `session_level: true`",
        type="object", category=ASSIGN, see_also=("cases",),
    ),
    "sessions.enabled": _D(
        "Build sessions at startup", type="boolean", default=False, category=ASSIGN,
    ),
    "sessions.key": _D(
        "Item field holding the session id. Unset, detection tries session_id "
        "then thread_id, looking inside `metadata` as well as at the top level",
        type="string", category=ASSIGN, example="thread_id",
    ),
    "sessions.attributes": _D(
        "Item fields lifted onto the session", type="array", category=ASSIGN,
    ),
    "assignment_hold_minutes": _D(
        "When an annotator would otherwise get no work, items other annotators "
        "hold are handed out anyway, and both keep them. With this set, items "
        "the holder has not reached move to the new annotator instead, and an "
        "item the holder has been shown stays theirs while they were given it "
        "or saved anything within this many minutes; after that it moves too. "
        "Use it with "
        "overlap_sample, where sharing held items double-codes more than the "
        "design asks",
        type="number", category=ASSIGN, minimum=0,
        see_also=("instance_reclaim", "num_annotators_per_item"),
    ),
    "instance_reclaim": _D(
        "Take assignments back from annotators who abandoned them so the items "
        "can go out again. `enabled` (false) and `timeout_hours` (24), plus "
        "optional `stale`, `manual`, `quality_control` and `prolific` sections "
        "each carrying `preserve_completed_annotations`",
        type="object", category=ASSIGN,
    ),
    "solo_mode": _D(
        "Single-coder loop. An LLM labels the corpus, you review where it is "
        "least sure, and the prompt is refined from your corrections",
        type="object", category=ASSIGN, see_also=("active_learning", "codebook"),
    ),
    "solo_mode.enabled": _D(
        "Turn solo mode on", type="boolean", default=False, category=ASSIGN,
    ),
    "max_request_mb": _D(
        "Largest request body the server accepts, in MB. The experiment "
        "runtime routes keep their own larger ceiling",
        type="number", default=64, category=SERVER,
    ),
    "media_access": _D(
        "Who may fetch a file in the media directory. per_item: a file that "
        "item data names goes only to people who have one of those items "
        "(plus admins and adjudicators); files no item names need a sign-in. "
        "signed_in: any signed-in account gets any file",
        type="string", default="per_item", example="signed_in",
        category=SERVER,
    ),
    "ai_requests_per_minute": _D(
        "AI requests one signed-in user's page may make per minute (hints, "
        "option highlights, critique, chat, prelabels, Boundary Lab probes, "
        "waveforms, think-aloud transcription). 0 turns the limit off",
        type="integer", default=120, category=SERVER,
    ),
    "solo_mode.owner": _D(
        "Username of the one person who runs the study. Only this account, an "
        "admin, or a request from the server's own machine may use solo mode; "
        "unset, only the last two. The name is reserved: issue the account "
        "with POST /admin/create_reset_token",
        type="string", category=ASSIGN,
    ),
    "solo_mode.labeling_models": _D(
        "Endpoints that label the corpus. Each is endpoint_type plus model, and "
        "optionally api_key, base_url, max_tokens, temperature, think, timeout. "
        "A decision model (endpoint_type systemone or laya) labels radio, "
        "select, likert and slider schemes in one pass and needs a generative "
        "model under revision_models",
        type="array", category=ASSIGN,
    ),
    "solo_mode.revision_models": _D(
        "Endpoints used to revise the prompt. Defaults to labeling_models",
        type="array", category=ASSIGN,
    ),
    "solo_mode.embedding": _D(
        "Embedder for diversity and textbox similarity; `model_name` defaults "
        "to all-MiniLM-L6-v2",
        type="object", category=ASSIGN,
    ),
    "solo_mode.uncertainty": _D(
        "How model uncertainty is estimated: `strategy` "
        "(direct_confidence, direct_uncertainty, token_entropy, "
        "sampling_diversity) and a `sampling_diversity` block",
        type="object", category=ASSIGN,
    ),
    "solo_mode.thresholds": _D(
        "The stopping and agreement thresholds -- including "
        "end_human_annotation_agreement (0.90) and minimum_validation_sample "
        "(50) -- plus the per-scheme-type match tolerances",
        type="object", category=ASSIGN,
    ),
    "solo_mode.instance_selection": _D(
        "Weights that decide what you are shown next: low_confidence_weight "
        "(0.4), diversity_weight (0.3), random_weight (0.2), "
        "disagreement_weight (0.1), and the opt-in edge_case_rule, cartography "
        "and llm_predicted weights. A `curriculum` block (enabled: false, "
        "warmup_items: 20, ramp_items: 30, difficulty_signal: confidence, "
        "window: 5) shows the easiest items first and then ramps up the "
        "difficulty",
        type="object", category=ASSIGN,
    ),
    "solo_mode.batches": _D(
        "Batch sizes for LLM labeling: llm_labeling_batch (50) and "
        "max_parallel_labels (200)",
        type="object", category=ASSIGN,
    ),
    "solo_mode.prompt_optimization": _D(
        "Prompt optimization, run only through POST /solo/api/optimize-prompt: "
        "enabled (true; false makes that route refuse) and target_accuracy "
        "(0.85). find_smallest_model, optimization_interval_seconds and the "
        "accuracy/length/consistency weights are accepted but have no effect",
        type="object", category=ASSIGN,
    ),
    "solo_mode.edge_case_rules": _D(
        "Edge-case rules the model writes when its confidence on an item is "
        "below confidence_threshold; reviewed on the rule review page",
        type="object", category=ASSIGN,
    ),
    "solo_mode.labeling_functions": _D(
        "Programmatic labeling functions run alongside the model",
        type="object", category=ASSIGN,
    ),
    "solo_mode.confidence_routing": _D(
        "Where an item goes by confidence band: auto-accept, review, or human",
        type="object", category=ASSIGN,
    ),
    "solo_mode.confusion_analysis": _D(
        "Confusion-pair analysis over model-versus-human disagreements",
        type="object", category=ASSIGN,
    ),
    "solo_mode.suggestions": _D(
        "When the annotator sees the LLM's suggestion: display (before_label, "
        "after_label or blind_sample), blind_rate (0.2) and "
        "minimum_blind_sample (20). Agreement is split into blind and shown, "
        "and the handoff to the LLM reads blind agreement once there is enough",
        type="object", category=ASSIGN,
    ),
    "solo_mode.cache": _D(
        "Reuse the stored reply for an identical labeling call: enabled "
        "(true). Kept in state_dir",
        type="object", category=ASSIGN,
    ),
    "solo_mode.gold": _D(
        "Items with known answers for scoring prompt versions: file (JSON, "
        "JSONL, CSV or TSV inside the project), id_key (id), label_key "
        "(label), and text_key for items outside the corpus",
        type="object", category=ASSIGN,
    ),
    "solo_mode.jury": _D(
        "Several models vote on each item and the plurality label wins: "
        "enabled (false), models (two or more), early_stop (true). Not with "
        "confidence_routing",
        type="object", category=ASSIGN,
    ),
    "solo_mode.suggestions.display": _D(
        "before_label shows the LLM's suggestion before the annotator answers; "
        "after_label never does, and a disagreement then opens the resolution "
        "page; blind_sample hides it on a blind_rate fraction of items",
        type="string", default="before_label", category=ASSIGN,
        example="blind_sample",
    ),
    "solo_mode.suggestions.blind_rate": _D(
        "Fraction of items labelled without the suggestion under blind_sample. "
        "Which items is fixed per study, so a reload keeps them blind",
        type="number", default=0.2, category=ASSIGN,
    ),
    "solo_mode.suggestions.minimum_blind_sample": _D(
        "Blind comparisons needed before the handoff to the LLM reads blind "
        "agreement. Under after_label and blind_sample the handoff waits for them",
        type="integer", default=20, category=ASSIGN,
    ),
    "solo_mode.cache.enabled": _D(
        "Reuse the stored reply for a labeling call with the same model, "
        "temperature, prompt, item and response schema. Turn off to measure "
        "run-to-run variation",
        type="boolean", default=True, category=ASSIGN,
    ),
    "solo_mode.gold.file": _D(
        "Gold-label file inside the project: JSON, JSONL, CSV or TSV",
        type="string", category=ASSIGN, example="data/gold.jsonl",
    ),
    "solo_mode.gold.id_key": _D(
        "Field holding the item id; it matches the corpus's id_key",
        type="string", default="id", category=ASSIGN,
    ),
    "solo_mode.gold.label_key": _D(
        "Field holding the known answer", type="string", default="label",
        category=ASSIGN,
    ),
    "solo_mode.gold.text_key": _D(
        "Field holding the item text, for gold items that are not in the corpus",
        type="string", category=ASSIGN,
    ),
    "solo_mode.jury.enabled": _D(
        "Label each item by a vote of jury.models instead of the first "
        "labeling model that answers",
        type="boolean", default=False, category=ASSIGN,
    ),
    "solo_mode.jury.models": _D(
        "Two or more endpoints, in the same shape as labeling_models",
        type="array", category=ASSIGN,
    ),
    "solo_mode.jury.early_stop": _D(
        "Skip the remaining jurors once their votes could not change the "
        "winner. Not applied to multiselect",
        type="boolean", default=True, category=ASSIGN,
    ),
    "solo_mode.state_dir": _D(
        "Where solo-mode state is persisted", type="string", category=ASSIGN,
    ),
    # === labeling_engine ===================================================
    "labeling_engine": _D(
        "Machines label the corpus and human labels calibrate and certify them. "
        "Each source's predictions are kept per version, every human request "
        "records how its item was sampled, and contracts state the quality "
        "guarantee the accepted labels must meet",
        type="object", category=AI, see_also=("solo_mode", "machine_annotators"),
    ),
    "labeling_engine.enabled": _D(
        "Turn the labeling engine on", type="boolean", default=False, category=AI,
    ),
    "labeling_engine.schemas": _D(
        "Scheme names the engine labels. Unset means every scheme it supports",
        type="array", category=AI,
    ),
    "labeling_engine.sources": _D(
        "Machine labelers. Each has an `id` and a `kind` (llm, vlm, decision, "
        "detector, asr, trained, lf, jury, judge, static, fixture, simulator), "
        "plus endpoint_type, model, base_url, api_key, temperature, max_tokens, "
        "prompt and `confidence` (method auto, verbalized, k_sample, logprob or "
        "native) as the kind needs. `machine_annotator: true` also shows the "
        "source's current predictions as a declared machine rater under its id, "
        "for agreement and adjudication",
        type="array", category=AI,
    ),
    "labeling_engine.cascade": _D(
        "Source ids tried in order. An item a tier is not confident enough "
        "about goes to the next, and after the last one to a human. Defaults "
        "to the first source",
        type="array", category=AI,
    ),
    "labeling_engine.contracts": _D(
        "Quality targets. Each has `kind` (selective_risk, ppi, "
        "no_worse_than_human, budget_first, distributional, threshold_legacy), "
        "`schema` and `confidence` (0.9), plus the kind's own keys: `error` "
        "and `per_class` for selective_risk, `estimand`, `by` and `max_width` for "
        "ppi, "
        "`epsilon` for no_worse_than_human, `human_labels` or `human_usd` for "
        "budget_first, `max_distance` and `groups_by` for distributional, "
        "`threshold` for threshold_legacy",
        type="array", category=AI,
    ),
    "labeling_engine.humans": _D(
        "Who labels for the engine and how their labels are sampled",
        type="object", category=AI,
    ),
    "labeling_engine.humans.pools": _D(
        "Any of team, crowd and solo", type="array", default=["team"], category=AI,
    ),
    "labeling_engine.humans.dev_fraction": _D(
        "Share of calibration labels used to fit calibrators and choose "
        "thresholds. The rest are held out to test the contract",
        type="number", default=0.5, category=AI,
    ),
    "labeling_engine.humans.calibration_rate": _D(
        "Fraction of items drawn at random for blind calibration, or `auto` to "
        "let the planner size the sample from the contracts",
        type="number|string", default="auto", category=AI,
    ),
    "labeling_engine.humans.min_calibration_per_class": _D(
        "Calibration labels each predicted class needs before a per-class "
        "contract is tested", type="integer", default=10, category=AI,
    ),
    "labeling_engine.humans.audit_rate": _D(
        "Fraction of auto-accepted labels sent back to a human, blind, to "
        "watch for drift", type="number", default=0.02, category=AI,
    ),
    "labeling_engine.humans.overlap": _D(
        "Fraction of the calibration sample sent to overlap_k people instead "
        "of one, for the human-human baseline and the no_worse_than_human "
        "contract", type="number", default=0.0, category=AI,
    ),
    "labeling_engine.humans.overlap_k": _D(
        "People per item on the overlap share of the calibration sample. The "
        "no_worse_than_human contract needs at least 3",
        type="integer", default=3, category=AI,
    ),
    "labeling_engine.humans.truth": _D(
        "How several people's labels on one item become the label the contracts "
        "test against: majority, or dawid_skene to weight each rater by their "
        "estimated reliability. An adjudicated label always wins",
        type="string", default="majority", category=AI,
    ),
    "labeling_engine.humans.verify_visibility": _D(
        "Whether the machine label is shown on verify requests (shown or "
        "blind). Calibration, certification and audit requests are always "
        "blind", type="string", default="shown", category=AI,
    ),
    "labeling_engine.humans.distribution_k": _D(
        "Human labels per item for a distributional contract",
        type="integer", default=5, category=AI,
    ),
    "labeling_engine.crowd": _D(
        "Crowd recruitment for the crowd pool. Only Prolific is supported",
        type="object", category=AI,
    ),
    "labeling_engine.crowd.provider": _D(
        "Crowd provider", type="string", default="prolific", category=AI,
    ),
    "labeling_engine.crowd.study_id": _D(
        "The Prolific study the engine adds places to", type="string", category=AI,
    ),
    "labeling_engine.crowd.reward_usd": _D(
        "Reward per participant, used to cost places against budgets.human_usd",
        type="number", category=AI,
    ),
    "labeling_engine.crowd.per_worker_quota": _D(
        "Requests one participant is expected to complete",
        type="integer", default=20, category=AI,
    ),
    "labeling_engine.budgets": _D(
        "Spending limits: `model_usd`, `human_usd` and `human_labels`",
        type="object", category=AI,
    ),
    "labeling_engine.budgets.model_usd": _D(
        "Most the engine may spend on model calls, in US dollars. A call to a "
        "model with no price is refused while this is set; ai_budget.prices "
        "gives it one",
        type="number", category=AI,
    ),
    "labeling_engine.budgets.human_usd": _D(
        "Most the engine may spend on crowd work, in US dollars. Required "
        "before features.crowd_live_spend can be turned on",
        type="number", category=AI,
    ),
    "labeling_engine.budgets.human_labels": _D(
        "Most human labels the engine may request", type="number", category=AI,
    ),
    "labeling_engine.runtime": _D(
        "How model calls are run", type="object", category=AI,
    ),
    "labeling_engine.runtime.batch_size": _D(
        "Items per committed chunk", type="integer", default=32, category=AI,
    ),
    "labeling_engine.runtime.concurrency": _D(
        "Concurrent calls per endpoint unless a source sets its own",
        type="integer", default=4, category=AI,
    ),
    "labeling_engine.runtime.cache": _D(
        "Reuse a stored reply when the same source version is asked the same "
        "question", type="boolean", default=True, category=AI,
    ),
    "labeling_engine.runtime.retries": _D(
        "Extra attempts for a call that timed out, lost its connection or got a "
        "429 or 5xx. Each attempt is logged", type="integer", default=2, category=AI,
    ),
    "labeling_engine.runtime.planner_interval": _D(
        "Seconds between planner passes in a running server",
        type="number", default=30, category=AI,
    ),
    "labeling_engine.runtime.hold_minutes": _D(
        "Minutes a person may hold a request without answering before it goes back "
        "to the pool",
        type="number", default=60, category=AI,
    ),
    "labeling_engine.features": _D(
        "Optional parts of the engine: all off by default except drift",
        type="object", category=AI,
    ),
    "labeling_engine.features.distill": _D(
        "Train a cheaper model on human and certified labels and add it as the "
        "first tier", type="boolean", default=False, category=AI,
    ),
    "labeling_engine.features.optimize": _D(
        "Each planner pass scores every subset of the cascade on dev labels and "
        "reports the cheapest that keeps the contracts' coverage; nothing is "
        "applied", type="boolean", default=False, category=AI,
    ),
    "labeling_engine.features.drift": _D(
        "Suspend auto-acceptance when audit labels show accuracy has fallen "
        "(set false to only report a breach)",
        type="boolean", default=True, category=AI,
    ),
    "labeling_engine.features.crowd_recruit": _D(
        "Work out how many crowd places open requests need. Without "
        "crowd_live_spend this only reports what it would do",
        type="boolean", default=False, category=AI,
    ),
    "labeling_engine.features.crowd_live_spend": _D(
        "Let the engine add crowd places and spend money, within "
        "budgets.human_usd", type="boolean", default=False, category=AI,
    ),
    "labeling_engine.features.pii_redaction": _D(
        "Mask personal data in text sent to remote models and record what was "
        "masked", type="boolean", default=False, category=AI,
    ),
    "labeling_engine.features.payload_capture": _D(
        "Keep the full prompt and reply of each model call next to the call "
        "log. Off by default because it stores item text",
        type="boolean", default=False, category=AI,
    ),
    "labeling_engine.redaction": _D(
        "PII redaction settings: `categories` to mask", type="object", category=AI,
    ),
    "labeling_engine.redaction.categories": _D(
        "What to mask: email, url, ip, card, ssn, phone, handle (default: all)",
        type="array", category=AI,
    ),
    "labeling_engine.distill": _D(
        "Distillation settings: `trainer`, `min_labels`, `every`, "
        "`include_silver`",
        type="object", category=AI,
    ),
    "labeling_engine.distill.trainer": _D(
        "A trainer from potato/training", type="string", default="sklearn-text",
        category=AI,
    ),
    "labeling_engine.distill.min_labels": _D(
        "Train only once this many labels exist", type="integer", default=200,
        category=AI,
    ),
    "labeling_engine.distill.every": _D(
        "Retrain when the label count has grown by this factor", type="number",
        default=2.0, category=AI,
    ),
    "labeling_engine.distill.include_silver": _D(
        "Also train on machine labels a contract certified", type="boolean",
        default=True, category=AI,
    ),
    "labeling_engine.distill.modality": _D(
        "What the distilled model reads: text, image (each item's image file, "
        "through CLIP embeddings), or auto (image when most items name an "
        "image file)", type="string", default="auto", category=AI,
        example="image",
    ),
    "labeling_engine.distill.image_field": _D(
        "The item field holding the image, when it is not the text_key",
        type="string", category=AI,
    ),
    # === model_training =====================================================
    "model_training": _D(
        "Train models on the study's annotations from the admin Training page, "
        "and optionally publish their predictions back as prelabels",
        type="object", category=AI, see_also=("labeling_engine",),
    ),
    "model_training.enabled": _D(
        "Turn model training on", type="boolean", default=False, category=AI,
    ),
    "model_training.queue_max": _D(
        "Runs that may wait behind the one in progress. A start from the "
        "Training page or the API while a run is in progress joins the queue; "
        "beyond this many it is refused",
        type="integer", default=10, category=AI,
    ),
    "model_training.retain_runs": _D(
        "Finished runs kept in the run ledger. Older runs are dropped from it "
        "unless their predictions are still stored; run directories stay on "
        "disk", type="integer", default=5, category=AI,
    ),
    "model_training.grace_seconds": _D(
        "Seconds a cancelled run is given to exit before it is killed",
        type="integer", default=20, category=AI,
    ),
    "model_training.split_seed": _D(
        "Seed for the train/validation/test split", type="integer", default=0,
        category=AI,
    ),
    "model_training.splits": _D(
        "Split fractions as a mapping of train, val and test. Unset, 0.7 / "
        "0.15 / 0.15. Membership is a seeded hash of the instance id, so it "
        "is stable across runs",
        type="object", default={"train": 0.7, "val": 0.15, "test": 0.15},
        category=AI, example={"train": 0.8, "val": 0.1, "test": 0.1},
    ),
    "model_training.aggregation": _D(
        "How several annotators' labels become one training label",
        type="string", default="consensus", category=AI,
    ),
    "model_training.auto_retrain": _D(
        "Retrain as annotations arrive: `enabled`, `trainer`, `schemas`, "
        "`min_interval_s` (default 600, seconds since the last run), "
        "`update_frequency` (default 25, new annotations since the last run), "
        "`params` (passed to the trainer) and `accept_licence` (true to "
        "confirm the licence of a trainer that asks, such as "
        "`ultralytics-detect`)",
        type="object", category=AI,
    ),
    "model_training.max_wall_seconds": _D(
        "Time limit for one run", type="number", category=AI,
    ),
    "model_training.max_ram_mb": _D(
        "Memory limit for one run", type="number", category=AI,
    ),
    "model_training.device": _D(
        "auto, cpu, cuda or mps", type="string", default="auto", category=AI,
    ),
    "model_training.num_threads": _D(
        "CPU threads for one run", type="integer", category=AI,
    ),
    "model_training.backend": _D(
        "Backend runs use unless one is chosen on the Training page: `local` "
        "or a name under `model_training.backends`",
        type="string", default="local", category=AI,
    ),
    "model_training.backends": _D(
        "Named places to run training. `type: ssh` (Potato connects, copies "
        "its code and starts the agent; keys `host`, `user`, `port`, "
        "`identity_file`, `python`, `gpus`, `min_free_gpu_mb`, `remote_dir`, "
        "`fetch_artifacts`, `max_artifact_mb`, `keep_remote`, `ssh_options`, "
        "`env`, `packages`, `num_threads`, `connect_timeout_s`) or "
        "`type: agent` (a `potato training agent` started by hand), or "
        "`type: slurm` (the agent runs on a cluster's login node and submits "
        "the worker with sbatch; the ssh keys except `gpus` and `packages`, "
        "plus `job_python`, `gres`, `time`, `nice`, `partition`, "
        "`cpus_per_task`, `mem`, `sbatch_options`, `prelude`, "
        "`poll_interval_s`, `exit_grace_s`, `job_name`; `remote_dir` is required and must "
        "be shared with the compute nodes). All take `heartbeat_timeout_s` "
        "and `queue_timeout_s`",
        type="object", category=AI,
    ),
    "model_training.trainer_params": _D(
        "Parameter defaults per trainer, such as `hf-text-classification: "
        "{model_name: ..., lora: true}`. A run's own parameters override "
        "them. Names a trainer does not take are refused",
        type="object", category=AI,
    ),
    "model_training.max_predictions_mb": _D(
        "Largest predictions upload accepted from a remote agent",
        type="number", default=512, category=AI,
    ),
    "model_training.writeback": _D(
        "Publish a run's predictions as prelabels", type="object", category=AI,
    ),
    "model_training.tiling": _D(
        "Cut whole-slide and other large images into tiles when a detection "
        "or segmentation bundle is built, and merge the tile predictions back "
        "into one prediction per image", type="object", category=AI,
    ),
    "model_training.tiling.enabled": _D(
        "auto tiles slide formats and images whose longer side is at least "
        "auto_min_side; true tiles every image; false never tiles",
        type="string", default="auto", category=AI,
    ),
    "model_training.tiling.auto_min_side": _D(
        "Longer side, in pixels, from which auto tiles an image",
        type="integer", default=4096, category=AI,
    ),
    "model_training.tiling.tile_size": _D(
        "Side of a tile in the pixels the trainer sees", type="integer",
        default=1024, category=AI,
    ),
    "model_training.tiling.overlap": _D(
        "Pixels shared by neighbouring tiles, at most half of tile_size. An "
        "object larger than this can be found in pieces", type="integer",
        default=128, category=AI,
    ),
    "model_training.tiling.downsample": _D(
        "Full-resolution pixels per tile pixel; 4 trains a 40x slide at 10x",
        type="number", default=1.0, category=AI,
    ),
    "model_training.tiling.mpp": _D(
        "Microns per tile pixel, from the slide's own resolution; overrides "
        "downsample when the slide records one", type="number", category=AI,
    ),
    "model_training.tiling.background": _D(
        "Empty tiles sampled per tile with an object, as negatives. Assumes "
        "every object on an annotated image was drawn; set 0 when slides are "
        "annotated sparsely", type="number", default=0.25, category=AI,
    ),
    "model_training.tiling.max_predict_tiles": _D(
        "Most tiles predicted on per image; the ones with the most tissue "
        "are kept", type="integer", default=2000, category=AI,
    ),
    "model_training.tiling.min_visible": _D(
        "Share of an object that must be inside a tile to train on it there",
        type="number", default=0.4, category=AI,
    ),
    "model_training.tiling.tissue_threshold": _D(
        "Share of a slide tile that must be tissue to predict on it",
        type="number", default=0.05, category=AI,
    ),
    "model_training.writeback.schemas": _D(
        "Schemes whose predictions are published", type="array", category=AI,
    ),
    "model_training.writeback.min_confidence": _D(
        "Predictions below this confidence are not published",
        type="number", default=0.0, category=AI,
    ),
    "model_training.writeback.field": _D(
        "Item field the prelabels are written to", type="string",
        default="predictions", category=AI,
    ),
    "model_training.writeback.include_unlabeled": _D(
        "Also predict on, and prelabel, the items nobody has labelled yet "
        "(otherwise only the held-out val and test items get predictions)",
        type="boolean", default=False, category=AI,
    ),
    "solo_mode.refinement_loop": _D(
        "The automatic refine-evaluate-keep cycle over the labeling prompt",
        type="object", category=ASSIGN,
    ),
    "solo_mode.refinement_loop.enabled": _D(
        "Run the refinement cycle", type="boolean", category=ASSIGN,
    ),
    "solo_mode.refinement_loop.trigger_interval": _D(
        "New human labels between cycles", type="integer", category=ASSIGN,
    ),
    "solo_mode.refinement_loop.max_cycles": _D(
        "Cycles before the loop stops", type="integer", category=ASSIGN,
    ),
    "solo_mode.refinement_loop.require_approval": _D(
        "Hold a candidate prompt until it is approved, rather than adopting it",
        type="boolean", category=ASSIGN,
        see_also=("solo_mode.refinement_loop.auto_apply_suggestions",),
    ),
    "solo_mode.refinement_loop.auto_apply_suggestions": _D(
        "Apply the loop's suggestions without asking. When false, they wait "
        "on the solo status page for Approve or Reject",
        type="boolean", category=ASSIGN,
    ),
    "solo_mode.refinement_loop.dry_run": _D(
        "Score candidates but never adopt one", type="boolean", category=ASSIGN,
    ),
    "item_store": _D(
        "Where item payloads live. `backend` is memory (the default) or paged; "
        "paged writes to `path` -- .item_cache.sqlite under the output "
        "directory when unset -- and keeps `cache_size` items resident. An "
        "unknown backend warns and falls back to memory rather than refusing "
        "to start",
        type="object", category=DATA, see_also=("partial_loading",),
    ),
    "item_store.backend": _D(
        "memory or paged", type="string", default="memory", category=DATA,
    ),
    "item_store.path": _D(
        "SQLite file the paged backend uses", type="string", category=DATA,
    ),
    "item_store.cache_size": _D(
        "Items the paged backend keeps in memory", type="integer", category=DATA,
    ),

    # -------------------------------------------------- annotation features --
    "auto_redirect_on_completion": _D(
        "Send annotators to the crowd platform's completion URL when they "
        "finish, instead of leaving them on the done page",
        type="boolean", default=False, category=ANNOT_FEAT,
        see_also=("crowdsourcing", "completion_code"),
    ),
    "auto_redirect_delay": _D(
        "Milliseconds on the completion page before that redirect fires",
        type="integer", default=5000, category=ANNOT_FEAT,
        see_also=("auto_redirect_on_completion",),
    ),
    "allow_phase_back_navigation": _D(
        "Let annotators go back to an earlier workflow phase. Off by default, "
        "so consent and training cannot be revisited and re-answered",
        type="boolean", default=False, category=ANNOT_FEAT,
    ),
    "export_annotation_format": _D(
        "Formats the periodic auto-export writes, as a list (a bare string is "
        "accepted). Empty means no auto-export",
        type="array|string", default=[], category=ANNOT_FEAT,
        see_also=("auto_export_interval", "output_annotation_format"),
    ),
    "auto_export_interval": _D(
        "Seconds between automatic exports",
        type="integer", default=60, category=ANNOT_FEAT,
        see_also=("export_annotation_format",),
    ),
    "export_include_phase_data": _D(
        "Include consent, instruction and survey responses in exports. Off by "
        "default: survey answers are usually where the PII is",
        type="boolean", default=False, category=ANNOT_FEAT,
    ),
    "export_include_typing_dynamics": _D(
        "Write typing_dynamics.csv, the per-field keystroke features and "
        "writing-process verdicts. Off by default: they describe identifiable "
        "annotators",
        type="boolean", default=False, category=ANNOT_FEAT,
    ),
    "export_include_authenticity": _D(
        "Write authenticity.csv, the per-item page-leave, copy, paste and "
        "automation paradata with its verdict. Off by default for the same "
        "reason",
        type="boolean", default=False, category=ANNOT_FEAT,
    ),
    "export_include_annotation_changes": _D(
        "Write annotation_changes.csv, the timestamped record of every answer "
        "revision. Off by default: it is far larger than the annotations and "
        "carries interaction detail not every study wants to distribute",
        type="boolean", default=False, category=ANNOT_FEAT,
    ),

    # --------------------------------------------------------------- media --
    "audio_annotation": _D(
        "Server-side waveform service backing audio_annotation schemes. Only "
        "read when the task actually has one",
        type="object", category=MEDIA,
    ),
    "audio_annotation.waveform_cache_dir": _D(
        "Where precomputed waveforms are cached. Relative paths resolve against "
        "task_dir; unset it is waveform_cache/ there",
        type="string", category=MEDIA,
    ),
    "audio_annotation.waveform_look_ahead": _D(
        "Clips whose waveforms are precomputed ahead of the annotator",
        type="integer", default=5, category=MEDIA,
    ),
    "audio_annotation.waveform_cache_max_size": _D(
        "Waveforms kept in the cache", type="integer", default=100, category=MEDIA,
    ),
    "audio_annotation.client_fallback_max_duration": _D(
        "Seconds of audio the browser may decode itself when the server has no "
        "waveform ready",
        type="integer", default=1800, category=MEDIA,
    ),

    # ---------------------------------------------------------- integration --
    "mturk": _D(
        "Amazon Mechanical Turk. Needs `enabled: true` and `config_file_path` "
        "pointing at the credentials YAML, plus boto3 installed. MTurk closed "
        "to new customers in July 2026 and the loader says so on startup",
        type="object", category=INTEG, see_also=("crowdsourcing", "prolific"),
    ),
    "huggingface_backup": _D(
        "Mirror the annotation directory to a Hugging Face dataset repo on a "
        "schedule. Needs `enabled` and `repo_id`; the token comes from `token` (env "
        "substitution is applied) or HF_TOKEN, and `schedule_minutes` sets the "
        "cadence. A misconfiguration logs an error and lets the server run",
        type="object", category=INTEG, see_also=("output_annotation_dir",),
    ),
    "backup": _D(
        "Mirror collected data off the host and restore it into an empty task "
        "at boot. `sinks` lists `{type: huggingface, repo_id}` and/or "
        "`{type: s3, bucket, prefix, region, endpoint_url}`; credentials come "
        "from the sink (env substitution applied), HF_TOKEN, or "
        "POTATO_S3_ACCESS_KEY_ID / POTATO_S3_SECRET_ACCESS_KEY. Copies the "
        "annotation directory and `.backup` snapshots of project.sqlite and "
        "datasets.sqlite. Supersedes `huggingface_backup`",
        type="object", category=INTEG,
        see_also=("huggingface_backup", "output_annotation_dir"),
    ),
    "backup.sinks": _D(
        "Where to send the backup. Each entry has a `type` of `huggingface` or "
        "`s3`; with several, restore reads the first that holds data",
        type="array", category=INTEG,
    ),
    "backup.schedule_minutes": _D(
        "Minutes between backup cycles", type="number", default=5, category=INTEG,
    ),
    "backup.restore_on_boot": _D(
        "When the output directory is empty at start, download the latest "
        "backup into it before any annotator state loads. Never overwrites "
        "local data",
        type="boolean", default=True, category=INTEG,
    ),
    "backup.enabled": _D(
        "Set false to keep the block but turn the backup off",
        type="boolean", default=True, category=INTEG,
    ),
    "webhooks": _D(
        "Post task events to external URLs as they happen",
        type="object", category=INTEG,
    ),
    "webhooks.enabled": _D(
        "Dispatch webhooks", type="boolean", default=False, category=INTEG,
    ),
    "webhooks.endpoints": _D(
        "Endpoints to post to, and which events each one wants",
        type="array", category=INTEG,
    ),

    # ------------------------------------------------------------ publishing --
    "publish": _D(
        "Dataset publishing options: `default_target` (archive, huggingface or "
        "zenodo) and an `options` block covering which splits are included, "
        "aggregation, min_annotators, PII scrubbing, media bundling and file "
        "format. Publishing works with none of this set",
        type="object", category=PUBLISHING, see_also=("dataset_metadata",),
    ),
    "dataset_metadata": _D(
        "Descriptive metadata for the generated dataset card and Zenodo "
        "deposit: license, authors, citation, keywords, version, funding, "
        "related_links, tags, task_categories. Title and description fall back "
        "to the task's own name and description",
        type="object", category=PUBLISHING, see_also=("publish",),
    ),

    # ---------------------------------------------------------------- agent --
    "live_agent": _D(
        "Run a live agent inside the annotation page, so annotators judge a "
        "conversation as it happens rather than a recorded trace. Its presence "
        "enables the feature, and an instance_display field of type live_agent "
        "renders it",
        type="object", category=AGENT, see_also=("agent_proxy", "instance_display"),
    ),
    "live_coding_agent": _D(
        "Same idea for a coding agent: runs the agent against a repository and "
        "streams its tool calls into a live_coding_agent display field",
        type="object", category=AGENT, see_also=("live_agent",),
    ),
    "live_coding_agent.backend_type": _D(
        "Which agent backend drives the session: ollama_tool_use, "
        "anthropic_tool_use, openai_tool_use, or claude_sdk (needs the "
        "claude-agent-sdk package and sandbox_mode: trusted, since Claude "
        "Code's tools run on the host)",
        type="string", default="ollama_tool_use", category=AGENT,
    ),
    "live_coding_agent.ai_config": _D(
        "Model settings passed to the backend (model name, endpoint, API key). "
        "Server-side only: a request cannot override it, because it carries "
        "credentials",
        type="object", category=AGENT,
    ),
    "live_coding_agent.working_dir": _D(
        "Repository the agent works on. In container and bubblewrap mode it is "
        "copied per session into a sandbox workspace, so agent edits never "
        "touch it; in trusted mode the agent works in it directly and its edits "
        "stay there. "
        "It may not be the task directory or contain it, overlap the annotation "
        "output, or contain the config file: the server refuses to start, since an "
        "annotator can read any workspace file back through the agent's Read tool. "
        "The default, '.', is the task directory, so set it (e.g. ./workspace)",
        type="string", default=".", category=AGENT,
    ),
    "live_coding_agent.max_turns": _D(
        "Stop the agent loop after this many turns",
        type="integer", default=50, category=AGENT,
    ),
    "live_coding_agent.system_prompt": _D(
        "Extra system prompt prepended to the agent's instructions",
        type="string", default="", category=AGENT,
    ),
    "live_coding_agent.sandbox_mode": _D(
        "Boundary the agent's tool calls run inside: container (Docker or "
        "Podman), bubblewrap (Linux hosts without a container runtime), or "
        "trusted (no isolation, requires "
        "acknowledge_untrusted_code_execution). The former docker, worktree "
        "and direct modes are deprecated aliases; worktree never provided "
        "isolation",
        type="string", default="container", category=AGENT,
        see_also=("live_coding_agent.acknowledge_untrusted_code_execution",),
    ),
    "live_coding_agent.container_cli": _D(
        "Container tool to drive: docker or podman. Rootless Podman needs no "
        "root daemon",
        type="string", default="docker", category=AGENT,
    ),
    "live_coding_agent.container_runtime": _D(
        "Alternative container runtime, passed straight through as --runtime. "
        "Use runsc for gVisor (syscall interception in userspace) or kata for "
        "a hardware VM boundary. Unset uses the daemon default",
        type="string", category=AGENT,
    ),
    "live_coding_agent.sandbox_image": _D(
        "Image the sandbox container runs. Point this at your own image to "
        "give the agent more tooling; pin a digest if you need reproducibility",
        type="string", default="python:3.12-slim", category=AGENT,
    ),
    "live_coding_agent.sandbox_network": _D(
        "Container network mode. Left at none the agent cannot reach the "
        "network, so it cannot exfiltrate what it reads",
        type="string", default="none", category=AGENT,
    ),
    "live_coding_agent.sandbox_user": _D(
        "uid:gid the sandboxed tools run as. Defaults to nobody; 0 and root are refused",
        type="string", default="65534:65534", category=AGENT,
    ),
    "live_coding_agent.sandbox_memory": _D(
        "Memory limit for the sandbox container, in Docker syntax",
        type="string", default="512m", category=AGENT,
    ),
    "live_coding_agent.sandbox_cpus": _D(
        "CPU limit for the sandbox container",
        type="number", default=1, category=AGENT,
    ),
    "live_coding_agent.sandbox_pids_limit": _D(
        "Maximum processes inside the sandbox container, which caps fork bombs",
        type="integer", default=128, category=AGENT,
    ),
    "live_coding_agent.sandbox_root": _D(
        "Directory holding per-session workspace copies. Defaults to a "
        ".potato-sandboxes directory beside working_dir",
        type="string", category=AGENT,
    ),
    "live_coding_agent.acknowledge_untrusted_code_execution": _D(
        "Required alongside sandbox_mode: trusted. Confirms you accept that "
        "annotator-editable tool calls, including arbitrary shell commands, "
        "run directly on this host as the Potato user",
        type="boolean", default=False, category=AGENT,
        see_also=("live_coding_agent.sandbox_mode",),
    ),

    # ----------------------------------------------------- agent evaluation --
    "datasets": _D(
        "Versioned evaluation datasets and experiment runs, served at /datasets",
        type="object", category=AGENT_EVAL,
    ),
    "datasets.enabled": _D(
        "Register the datasets surface", type="boolean", default=False,
        category=AGENT_EVAL,
    ),
    "datasets.storage": _D(
        "Where datasets are stored: file or sqlite. Anything else falls back to file",
        type="string", default="file", category=AGENT_EVAL,
    ),
    "datasets.agents": _D(
        "Named agents an experiment can call for each example, by name only: "
        "a run request names the agent and its URL, headers and keys come from "
        "here. Each entry has a type (http, openai, mcp, a2a, python or echo) and that "
        "type's settings, as in agent_proxy, plus input_key or input_template, "
        "response_fields, version, timeout_seconds, concurrency and retries. "
        "${VAR} in a value is read from the environment",
        type="object", category=AGENT_EVAL, see_also=("agent_proxy",),
        example={"support-bot": {"type": "http", "url": "https://agent.internal/chat",
                                 "headers": {"Authorization": "Bearer ${SUPPORT_BOT_TOKEN}"},
                                 "response_key": "answer", "input_key": "question",
                                 "version": "2026-12-01", "concurrency": 4}},
    ),
    "datasets.tool_simulations": _D(
        "Named sets of simulated tools an agent run can use instead of the real "
        "ones (a run request names one with simulated_tools). Each tool has a "
        "mode: static (response or responses), llm (the judge's model answers "
        "against description and output_schema), replay (an earlier "
        "experiment's recorded answers; on_miss fail or passthrough) or "
        "passthrough (POST to url). faults make tools fail on purpose (effect "
        "error, timeout, truncate, corrupt or empty; on_call or probability), "
        "and fault_plans names sets of faults, each run as its own experiment",
        type="object", category=AGENT_EVAL, see_also=("datasets.agents",),
        example={"travel": {"tools": {
            "get_weather": {"mode": "static", "response": {"sky": "clear"}},
            "search_flights": {"mode": "llm", "description": "Flights on a date"}}}},
    ),
    "datasets.tools_url": _D(
        "Where remote agents send simulated tool calls (this server's "
        "/datasets/api/tools, as the agent reaches it). Defaults to the "
        "server's own host and port",
        type="string", category=AGENT_EVAL, see_also=("datasets.tool_simulations",),
    ),
    "automation": _D(
        "Rules engine over incoming items: filter, sample, then act",
        type="object", category=AGENT_EVAL, see_also=("triage",),
    ),
    "automation.enabled": _D(
        "Run the rules", type="boolean", default=False, category=AGENT_EVAL,
    ),
    "automation.rules": _D(
        "Rules of `when` (the shared condition grammar), an optional sample "
        "rate, and the actions to take on a match",
        type="array", category=AGENT_EVAL,
    ),
    "curation": _D(
        "Semantic curation (the Catalog): an embedding index over items, "
        "similarity search, and saved slices that stay live as data arrives",
        type="object", category=AGENT_EVAL, see_also=("embeddings", "search"),
    ),
    "curation.enabled": _D(
        "Register the catalog", type="boolean", default=False, category=AGENT_EVAL,
    ),
    "curation.model_name": _D(
        "Embedding model", type="string", default="all-MiniLM-L6-v2",
        category=AGENT_EVAL,
    ),
    "curation.embed_on_ingest": _D(
        "Embed each item as it arrives. Off by default because it adds boot "
        "time and memory",
        type="boolean", default=False, category=AGENT_EVAL,
    ),
    "curation.text_key": _D(
        "Item field to embed. Empty means the item's text field",
        type="string", default="", category=AGENT_EVAL,
        see_also=("item_properties.text_key",),
    ),
    "plugins": _D(
        "Installed plugins to load, by name. A plugin adds annotation or "
        "display types; `potato plugins` lists the installed ones. Plugins "
        "run as Python inside the server, so only listed ones load",
        type="array", category=FEATURES,
    ),
    "grid_view": _D(
        "A page at /annotate/grid that labels many items at once for one "
        "radio, multiselect or triage scheme: select tiles, press a label",
        type="object", category=UI,
    ),
    "grid_view.enabled": _D("Serve the grid page", type="boolean", default=False, category=UI),
    "grid_view.scheme": _D(
        "The radio, multiselect or triage scheme the grid labels. Other schemes are "
        "answered on the normal page",
        type="string", category=UI,
    ),
    "grid_view.page_size": _D(
        "Items per grid page, from the annotator's own assignment",
        type="integer", default=24, category=UI,
    ),
    "validation": _D(
        "Settings read by `potato validate`, not by the running server",
        type="object", category=DEBUG,
    ),
    "validation.acknowledge": _D(
        "Warnings this study expects, so `validate --strict` stops failing on "
        "them. Each entry is a piece of a warning's text, at least 12 "
        "characters long; a warning containing it is listed as acknowledged "
        "and not counted. An entry that matches no warning is itself reported, "
        "so an acknowledgement that has gone stale does not hide the next "
        "problem. The server still logs these warnings at boot",
        type="array", default=[], category=DEBUG,
        example=["assignment_strategy: engine serves only the engine's requests"],
    ),
    "arena": _D(
        "Multi-model arena: send one prompt to several providers and collect "
        "side-by-side preferences",
        type="object", category=AGENT_EVAL,
    ),
    "arena.enabled": _D(
        "Register the arena", type="boolean", default=False, category=AGENT_EVAL,
    ),
    "arena.models": _D(
        "Models to fan out to. Each is endpoint_type plus model, with optional "
        "label, base_url, temperature and ai_config",
        type="array", category=AGENT_EVAL,
    ),
    "ai_budget": _D(
        "Cost estimate and spend cap for AI actions. The complaint about "
        "commercial platforms is not the price but the surprise -- credits "
        "consumed by auto-labelling and discovered at export time",
        type="object", category=AI, see_also=("ai_support",),
    ),
    "ai_budget.cap_usd": _D(
        "Dollar ceiling for this project's AI spend. A run projected to cross "
        "it is refused BEFORE it starts rather than halted partway, so it does "
        "not leave a part-labelled dataset and a bill for it. A run whose model "
        "has no price is refused too, since it cannot be checked against the "
        "ceiling; ai_budget.prices gives it one ([0, 0] for a model you host "
        "yourself)",
        type="number", category=AI, example=25.0,
    ),
    "ai_budget.prices": _D(
        "Per-model prices, USD per million tokens, as "
        "{model_substring: [input, output]}. Merged over the built-in table "
        "and matched by the same longest-substring rule, so a family name or "
        "one dated snapshot both work. A table shipped in a release is stale "
        "the moment a vendor ships a model, and cap_usd refuses a model with "
        "no price; this prices one without waiting for a release",
        type="object", category=AI, see_also=("ai_budget.cap_usd",),
    ),
    "decision_assist": _D(
        "A decision model (Laya, OpenJev, laya-serve or hosted Jev) on the "
        "annotation page: one forward pass gives a probability for every option "
        "in a fraction of a second (Laya: about 80 ms on a laptop GPU, 270 ms "
        "on its CPU), fast enough to run while the annotator works. The "
        "second look, option sets and the reference monitor use it. A feature "
        "that acts on a probability stays off for a scheme until a calibration "
        "fitted on min_calibration_labels labelled items covers it",
        type="object", category=AI, see_also=("assist_experiment", "assist_policy"),
    ),
    "decision_assist.enabled": _D("Turn the decision model on", type="boolean",
                                  default=False, category=AI),
    "decision_assist.source": _D(
        "The model: {endpoint_type: systemone or laya, base_url, model, "
        "calibration (a decision-calibrate run's calibration.json), "
        "api_key_env (an environment variable holding the key), timeout}",
        type="object", category=AI, required=True,
        example={"endpoint_type": "systemone", "base_url": "http://localhost:3000",
                 "model": "openjev"},
    ),
    "decision_assist.min_calibration_labels": _D(
        "Labelled items a scheme's calibration must have been fitted on before "
        "a feature acts on the model's probabilities for it",
        type="integer", default=100, category=AI,
    ),
    "decision_assist.schemes": _D(
        "Schemes the model answers (radio, select, likert, slider, triage, "
        "multiselect); all of those by default",
        type="array", category=AI,
    ),
    "decision_assist.second_look": _D(
        "After the annotator answers and presses Next, ask them to look again "
        "when the calibrated model is at least model_threshold sure of another "
        "label and gives theirs under annotator_threshold. The first answer is "
        "kept. Keys: enabled, schemes, model_threshold (0.9), "
        "annotator_threshold (0.05), reveal (none, label or distribution), "
        "placebo_rate (0.03), max_rate (0.15)",
        type="object", category=AI,
    ),
    "decision_assist.option_sets": _D(
        "Outline a conformal set of options that holds the study's annotators' "
        "answer with probability coverage, after the first answer by default. Keys: "
        "enabled, schemes, coverage (0.9), min_options (4), show (after_answer "
        "or before), score (lac or aps), min_coverage_labels",
        type="object", category=AI,
    ),
    "decision_assist.reference_monitor": _D(
        "Admin card: each annotator's rate of confident disagreement with the "
        "fixed reference model, with an anytime-valid interval and a flag when "
        "it rises. Off for a scheme until its calibration passes the gate. "
        "Annotators see nothing. Keys: enabled, schemes, confident "
        "(0.9), implausible (0.05), alpha (0.05), min_labels (30), every (25)",
        type="object", category=AI,
    ),
    "decision_assist.rationale_check": _D(
        'A note beside a "why?" text box when the explanation contradicts the chosen label, read by the decision model from the saved explanation. The model must run on this server. Keys: enabled, pairs, model_threshold (0.8), label_threshold (0.1), min_chars (20)',
        type="object", category=AI,
    ),
    "decision_assist.rationale_check.enabled": _D(
        'Turn the rationale check on',
        type="boolean", default=False, category=AI,
    ),
    "decision_assist.rationale_check.pairs": _D(
        '[{text: <text scheme>, label: <radio, select or likert scheme>}]: which box is read against which label',
        type="array", category=AI,
    ),
    "decision_assist.rationale_check.model_threshold": _D(
        'How sure the model, reading only the explanation, must be of another label',
        type="number", default=0.8, category=AI,
    ),
    "decision_assist.rationale_check.label_threshold": _D(
        'The highest probability it may give the chosen label',
        type="number", default=0.1, category=AI,
    ),
    "decision_assist.rationale_check.min_chars": _D(
        'Shortest explanation that is checked',
        type="integer", default=20, category=AI,
    ),
    "decision_assist.where_to_look": _D(
        "For long items, mark the paragraphs the decision model finds most likely to hold evidence for a scheme's question, with a meter of how much of the document was scrolled through. Ranks, so needs no calibration. Keys: enabled, schemes, top (3), min_paragraphs (4)",
        type="object", category=AI,
    ),
    "decision_assist.where_to_look.enabled": _D(
        'Turn the paragraph strip on',
        type="boolean", default=False, category=AI,
    ),
    "decision_assist.where_to_look.schemes": _D(
        'Schemes whose description the paragraphs are scored against',
        type="array", category=AI,
    ),
    "decision_assist.where_to_look.top": _D(
        'Paragraphs marked per item',
        type="integer", default=3, category=AI,
    ),
    "decision_assist.where_to_look.min_paragraphs": _D(
        'Items with fewer paragraphs (blocks split on blank lines) get no strip',
        type="integer", default=4, category=AI,
    ),
    "decision_assist.code_fit_check": _D(
        "After a coder applies a codebook code to an excerpt, an occasional note when the calibrated model finds the excerpt does not fit the code's current definition, with Keep, Recode and Revise the definition. Fitted on the study's own coding (POST /admin/api/code_fit). The model must run on this server. Keys: enabled, threshold (0.1), min_definition_chars (40), max_rate (0.1)",
        type="object", category=AI,
    ),
    "decision_assist.code_fit_check.enabled": _D(
        'Turn the code-definition check on',
        type="boolean", default=False, category=AI,
    ),
    "decision_assist.code_fit_check.threshold": _D(
        'A note when the calibrated probability that the excerpt fits is below this',
        type="number", default=0.1, category=AI,
    ),
    "decision_assist.code_fit_check.min_definition_chars": _D(
        'Codes with a shorter definition are not checked',
        type="integer", default=40, category=AI,
    ),
    "decision_assist.code_fit_check.max_rate": _D(
        "Most of a coder's checks that may show a note",
        type="number", default=0.1, category=AI,
    ),
    "decision_assist.candidate_ranking": _D(
        'Order candidates by the decision model: search results in the entity linker and ontology picker, and numbered chips on the likeliest antecedents in coreference. Asked in two orders and averaged. Keys: enabled, kinds, chips (3), max_candidates (52)',
        type="object", category=AI,
    ),
    "decision_assist.candidate_ranking.enabled": _D(
        'Turn candidate ranking on',
        type="boolean", default=False, category=AI,
    ),
    "decision_assist.candidate_ranking.kinds": _D(
        'Which pickers are ranked: coreference, entity, ontology',
        type="array", category=AI,
    ),
    "decision_assist.candidate_ranking.chips": _D(
        'Antecedents numbered in coreference',
        type="integer", default=3, category=AI,
    ),
    "decision_assist.candidate_ranking.max_candidates": _D(
        'Most candidates ranked; the rest keep their search order after them',
        type="integer", default=52, category=AI,
    ),
    "decision_assist.trace_locator": _D(
        "After the annotator says an agent run failed, shade the steps where the first error probably is and offer bisection questions. Fitted on the study's marked first errors (POST /admin/api/trace_locator). Keys: enabled, schemes, verdict ({scheme, failed}), region_mass (0.8)",
        type="object", category=AI,
    ),
    "decision_assist.trace_locator.enabled": _D(
        'Turn the first-error locator on',
        type="boolean", default=False, category=AI,
    ),
    "decision_assist.trace_locator.schemes": _D(
        'process_reward schemes it helps with',
        type="array", category=AI,
    ),
    "decision_assist.trace_locator.verdict": _D(
        "{scheme: <the run's outcome scheme>, failed: [labels]}: the region appears only once that scheme's saved answer is one of these",
        type="object", category=AI,
    ),
    "decision_assist.trace_locator.region_mass": _D(
        'Share of the first-error probability the shaded steps hold',
        type="number", default=0.8, category=AI,
    ),
    "decision_assist.adapt": _D(
        "Promote a laya-finetune checkpoint to the page's decision model when it beats the current one on held-out unassisted answers. Keys: enabled, scheme, promote (manual or auto), min_eval_labels (40)",
        type="object", category=AI,
    ),
    "decision_assist.adapt.enabled": _D(
        'Turn promotion on (Laya only)',
        type="boolean", default=False, category=AI,
    ),
    "decision_assist.adapt.scheme": _D(
        'The radio, select or likert scheme the models are compared on',
        type="string", category=AI,
    ),
    "decision_assist.adapt.promote": _D(
        'manual (an admin POSTs /admin/api/decision_assist/promotion) or auto (after every successful laya-finetune run)',
        type="string", default='manual', category=AI,
    ),
    "decision_assist.adapt.min_eval_labels": _D(
        'Fewest unassisted answers on untrained items before a comparison is made',
        type="integer", default=40, category=AI,
    ),
    "psychometrics.model_prior": _D(
        "Start each item at a calibrated decision model's probabilities instead of the class prior, so clear items can resolve with fewer people. A label that disagrees with the model always needs min_annotators_per_item. Keys: source (decision_assist), floor_rate (0.1), min_annotators (1)",
        type="object", category=AI,
    ),
    "psychometrics.model_prior.source": _D(
        'Where the prior comes from: decision_assist',
        type="string", default='decision_assist', category=AI,
    ),
    "psychometrics.model_prior.floor_rate": _D(
        'Share of items (by hash) that get no prior and the usual rule',
        type="number", default=0.1, category=AI,
    ),
    "psychometrics.model_prior.min_annotators": _D(
        'Fewest labels an item with an agreeing confident prior can resolve on',
        type="integer", default=1, category=AI,
    ),
    "decision_assist.disagreement_explainer": _D(
        "For adjudicators: the decision model's distribution on a disputed item, the sentences whose removal moves it most, and a tag (likely guideline gap, genuinely ambiguous) once calibrated. Keys: enabled, confident (0.8), unsure (0.6), top (3), max_sentences (40)",
        type="object", category=AI,
    ),
    "decision_assist.disagreement_explainer.enabled": _D(
        'Turn the explainer on',
        type="boolean", default=False, category=AI,
    ),
    "decision_assist.disagreement_explainer.confident": _D(
        'Model top probability at which people splitting is tagged a likely guideline gap',
        type="number", default=0.8, category=AI,
    ),
    "decision_assist.disagreement_explainer.unsure": _D(
        'Model top probability below which the item is tagged genuinely ambiguous',
        type="number", default=0.6, category=AI,
    ),
    "decision_assist.disagreement_explainer.top": _D(
        'Sentences shown',
        type="integer", default=3, category=AI,
    ),
    "decision_assist.disagreement_explainer.max_sentences": _D(
        'Most sentences left out one at a time',
        type="integer", default=40, category=AI,
    ),
    "assist_experiment.adaptive": _D(
        'Learn per annotator whether a surface helps, from the randomized exploration share of pairs, and give or withhold it on the other pairs. Keys: enabled, surfaces, explore (0.3), min_answers (20), margin (0.05), refit_seconds (60), per_class',
        type="object", category=AI,
    ),
    "assist_experiment.adaptive.enabled": _D(
        'Turn adaptive help on',
        type="boolean", default=False, category=AI,
    ),
    "assist_experiment.adaptive.surfaces": _D(
        'Surfaces the policy may give or withhold',
        type="array", category=AI,
    ),
    "assist_experiment.adaptive.explore": _D(
        'Share of pairs that keep their random arm; the policy learns from these only',
        type="number", default=0.3, category=AI,
    ),
    "assist_experiment.adaptive.min_answers": _D(
        "Exploration answers needed with the surface on and off before an annotator's policy acts",
        type="integer", default=20, category=AI,
    ),
    "assist_experiment.adaptive.margin": _D(
        'Difference in reference-match rate needed to give or withhold the surface',
        type="number", default=0.05, category=AI,
    ),
    "assist_experiment.adaptive.per_class": _D(
        'Learn and decide per label class as well: answers are filed under the item\'s reference label, and a pair is decided on the class the decision model predicts. Keys: enabled, scheme, min_answers (10), confident (0)',
        type="object", category=AI,
    ),
    "assist_experiment.adaptive.per_class.enabled": _D(
        'Turn per-class decisions on (needs decision_assist)',
        type="boolean", default=False, category=AI,
    ),
    "assist_experiment.adaptive.per_class.scheme": _D(
        'The radio, select, likert or triage scheme whose labels are the classes',
        type="string", category=AI,
    ),
    "assist_experiment.adaptive.per_class.min_answers": _D(
        'Exploration answers a class needs with the surface on and off before its own estimate is used',
        type="integer", default=10, category=AI,
    ),
    "assist_experiment.adaptive.per_class.confident": _D(
        'Lowest decision-model probability at which its predicted class is used; below it the overall estimate decides',
        type="number", default=0.0, category=AI,
    ),
    "assist_experiment.adaptive.refit_seconds": _D(
        'Seconds between refits of the per-annotator estimates',
        type="integer", default=60, category=AI,
    ),
    "active_pairs": _D(
        "Turn a pool of items into pairs for a pairwise scheme round by round, choosing each round's pairs by expected information under a Bradley-Terry fit. Keys: scheme, pairs_per_round (20), max_rounds (10), random_share (0.2), audit_rate (0.1), confident (0.95), seed, prior_weight (1)",
        type="object", category=AI,
    ),
    "active_pairs.scheme": _D(
        'The pairwise scheme (binary mode) the pairs are judged in',
        type="string", category=AI,
    ),
    "active_pairs.pairs_per_round": _D(
        'Pairs generated per round',
        type="integer", default=20, category=AI,
    ),
    "active_pairs.max_rounds": _D(
        'Rounds before the study stops generating pairs',
        type="integer", default=10, category=AI,
    ),
    "active_pairs.random_share": _D(
        "Share of each round's pairs drawn at random",
        type="number", default=0.2, category=AI,
    ),
    "active_pairs.audit_rate": _D(
        'Share of pairs the calibrated decision model is confident about that still go to people',
        type="number", default=0.1, category=AI,
    ),
    "active_pairs.confident": _D(
        'Model probability at which a pair counts as one it is confident about',
        type="number", default=0.95, category=AI,
    ),
    "active_pairs.seed": _D(
        'Seed for the random pairs',
        type="integer", default=0, category=AI,
    ),
    "active_pairs.prior_weight": _D(
        "Weight of the decision model's answer on a pair, in judgments",
        type="number", default=1.0, category=AI,
    ),
    "region_labels": _D(
        "A label chip preselected for a drawn region when a CLIP classifier fitted on the study's labelled regions is confident, and a gate that queues a critique's wrong-label flag only when the classifier agrees. Keys: enabled, schemes, confident (0.9), critique_below (0.2), min_labels (100), model, context_ratio",
        type="object", category=AI,
    ),
    "region_labels.enabled": _D(
        'Turn region label chips on',
        type="boolean", default=False, category=AI,
    ),
    "region_labels.schemes": _D(
        'image_annotation schemes',
        type="array", category=AI,
    ),
    "region_labels.confident": _D(
        'Calibrated probability at which the chip is preselected',
        type="number", default=0.9, category=AI,
    ),
    "region_labels.critique_below": _D(
        'A wrong_label critique flag is queued only when the classifier gives the drawn label less than this',
        type="number", default=0.2, category=AI,
    ),
    "region_labels.min_labels": _D(
        'Labelled regions the classifier must be fitted on',
        type="integer", default=100, category=AI,
    ),
    "region_labels.model": _D(
        'sentence-transformers CLIP model for the crop embeddings',
        type="string", default='clip-ViT-B-32', category=AI,
    ),
    "region_labels.context_ratio": _D(
        "Context added around a region's box when it is cropped",
        type="number", default=0.1, category=AI,
    ),
    "span_snapping": _D(
        "Snap a dragged span's edges to the nearest likely token boundary from the scheme's newest hf-token-classification run; Undo and Alt skip it. Keys: enabled, schemes, threshold (0.8), max_tokens (2)",
        type="object", category=AI,
    ),
    "span_snapping.enabled": _D(
        'Turn span snapping on',
        type="boolean", default=False, category=AI,
    ),
    "span_snapping.schemes": _D(
        'span schemes',
        type="array", category=AI,
    ),
    "span_snapping.threshold": _D(
        'How likely a boundary must be',
        type="number", default=0.8, category=AI,
    ),
    "span_snapping.max_tokens": _D(
        'How far an edge may move, in tokens',
        type="integer", default=2, category=AI,
    ),
    "segment_proposals": _D(
        'Ghost segments where voice-activity detection or diarization found speech, for audio_annotation and video_annotation schemes, computed on this server for local media. Keys: enabled, schemes, source (vad or diarization), min_seconds (0.4), label_sets',
        type="object", category=AI,
    ),
    "segment_proposals.label_sets": _D(
        'For each proposed segment, a conformal set of likely labels from its words: a local Whisper transcript scored by the decision model, with a threshold fitted on the study\'s labelled segments (POST /admin/api/segment_label_sets). Offered as Add-as buttons, never applied. Keys: enabled, coverage (0.9), min_labels (30), asr_model (base), language',
        type="object", category=AI,
    ),
    "segment_proposals.label_sets.enabled": _D(
        'Turn label sets on (needs a local decision_assist model)',
        type="boolean", default=False, category=AI,
    ),
    "segment_proposals.label_sets.coverage": _D(
        'How often the set should hold the annotator\'s label',
        type="number", default=0.9, category=AI,
    ),
    "segment_proposals.label_sets.min_labels": _D(
        'Labelled segments with words the fit must use before sets are shown',
        type="integer", default=30, category=AI,
    ),
    "segment_proposals.label_sets.asr_model": _D(
        'Whisper model for the transcript (a size name or a CTranslate2 directory)',
        type="string", default="base", category=AI,
    ),
    "segment_proposals.label_sets.language": _D(
        'Language code for the transcript; detected when unset',
        type="string", category=AI,
    ),
    "segment_proposals.enabled": _D(
        'Turn segment proposals on',
        type="boolean", default=False, category=AI,
    ),
    "segment_proposals.schemes": _D(
        'audio_annotation or video_annotation schemes',
        type="array", category=AI,
    ),
    "segment_proposals.source": _D(
        'vad (Silero) or diarization (sherpa-onnx, with speakers)',
        type="string", default='vad', category=AI,
    ),
    "segment_proposals.min_seconds": _D(
        'Shortest segment offered',
        type="number", default=0.4, category=AI,
    ),
    "assist_experiment": _D(
        "Named assistance arms, assigned by a salted hash per (annotator, item) "
        "pair, per annotator, or per block of items: [{name, weight, "
        "surfaces}], where surfaces are the AI features the arm gets "
        "(suggestion, option_sets, second_look, ...). An arm named none gets "
        "no assistance. ai_support.holdout.fraction is the two-arm case",
        type="object", category=AI, see_also=("ai_support",),
    ),
    "assist_policy": _D(
        "Where item text may go for AI assistance: data_locality local_only "
        "(a remote assistance endpoint is a startup error), redact_remote (remote calls "
        "get masked text) or any; remote_fields, the item fields a remote "
        "call may carry; escalation, the order models are tried in",
        type="object", category=AI,
    ),
    "assist_experiment.arms": _D(
        'The arms: a list of {name, weight, surfaces}. surfaces names the AI features an arm gets (suggestion, option_highlighting, option_sets, second_look, keywords, rationales, chat, critique, pre_annotation, rationale_check, where_to_look, code_fit, candidate_ranking, trace_locator, region_label, span_snapping, segment_proposals, segment_label_sets); an arm with no list gets every one, and an arm named none gets none',
        type="array", category=AI,
    ),
    "assist_experiment.unit": _D(
        "What is randomised: pair (each annotator-item pair, the default), annotator (one arm per annotator) or block (blocks of block_size items in each annotator's order, for a within-person crossover)",
        type="string", default='pair', category=AI,
    ),
    "assist_experiment.salt": _D(
        'Mixed into the assignment hash. Fixed for a study: changing it reassigns every pair, and it is refused once any answer exists',
        type="string", category=AI,
    ),
    "assist_experiment.block_size": _D(
        'Items per block when unit is block',
        type="integer", default=20, category=AI,
    ),
    "assist_policy.data_locality": _D(
        'local_only (the endpoints of ai_support, chat_support, decision_assist.source, solo_mode.labeling_models and judge_alignment.ai_support must be local: vllm, ollama or laya, a systemone server on loopback, or another server on this machine whose model has no price on record; a remote one is a startup error. Other AI features are not checked), redact_remote (remote calls get PII-masked text and only remote_fields) or any',
        type="string", default='any', category=AI,
    ),
    "assist_policy.remote_fields": _D(
        'Item fields a remote AI call may carry when data_locality allows remote calls',
        type="array", category=AI,
    ),
    "assist_policy.escalation": _D(
        "The order assistance is tried in: a list of {tier: decision, local_llm or remote_llm, when}. when is a condition such as 'decision.max_p < 0.8' or 'local_llm.unavailable'",
        type="array", category=AI,
    ),
    "decision_assist.option_sets.enabled": _D(
        'Turn option sets on',
        type="boolean", default=False, category=AI,
    ),
    "decision_assist.option_sets.schemes": _D(
        'Schemes that get option sets (radio or select); all eligible ones by default',
        type="array", category=AI,
    ),
    "decision_assist.option_sets.coverage": _D(
        'How often the outlined set should hold the right answer, from 0.5 to 0.99',
        type="number", default=0.9, category=AI,
    ),
    "decision_assist.option_sets.min_options": _D(
        'Fewest options a scheme needs for sets: on a two-option scheme a set of one is a suggestion',
        type="integer", default=4, category=AI,
    ),
    "decision_assist.option_sets.show": _D(
        'after_answer (outline once the annotator has answered) or before',
        type="string", default='after_answer', category=AI,
    ),
    "decision_assist.option_sets.score": _D(
        'Conformal score: lac (1 - p(label), small sets) or aps (adaptive, sizes follow difficulty more closely)',
        type="string", default='lac', category=AI,
    ),
    "decision_assist.option_sets.min_coverage_labels": _D(
        'Labelled items the set threshold is fitted on before sets are shown',
        type="integer", default=100, category=AI,
    ),
    "decision_assist.reference_monitor.enabled": _D(
        'Turn the reference monitor on',
        type="boolean", default=False, category=AI,
    ),
    "decision_assist.reference_monitor.schemes": _D(
        'Schemes it watches; all answerable ones by default',
        type="array", category=AI,
    ),
    "decision_assist.reference_monitor.confident": _D(
        'How sure the model must be of another label for an answer to count as a confident disagreement',
        type="number", default=0.9, category=AI,
    ),
    "decision_assist.reference_monitor.implausible": _D(
        "The highest probability the model may give the annotator's label for it to count",
        type="number", default=0.05, category=AI,
    ),
    "decision_assist.reference_monitor.alpha": _D(
        "Error level of the anytime-valid interval on each annotator's rate",
        type="number", default=0.05, category=AI,
    ),
    "decision_assist.reference_monitor.min_labels": _D(
        'Unassisted labels an annotator needs before they can be flagged',
        type="integer", default=30, category=AI,
    ),
    "decision_assist.reference_monitor.every": _D(
        'Recompute after this many new saves',
        type="integer", default=25, category=AI,
    ),
    "decision_assist.second_look.enabled": _D(
        'Turn the second look on',
        type="boolean", default=False, category=AI,
    ),
    "decision_assist.second_look.schemes": _D(
        'Schemes that get it (radio, select, likert, slider, triage, multiselect); all eligible ones by default',
        type="array", category=AI,
    ),
    "decision_assist.second_look.model_threshold": _D(
        "How sure the calibrated model must be of a label other than the annotator's",
        type="number", default=0.9, category=AI,
    ),
    "decision_assist.second_look.annotator_threshold": _D(
        "The highest probability the model may give the annotator's label",
        type="number", default=0.05, category=AI,
    ),
    "decision_assist.second_look.reveal": _D(
        "What the prompt shows: none (only asks to look again), label (names the model's label) or distribution",
        type="string", default='none', category=AI,
    ),
    "decision_assist.second_look.placebo_rate": _D(
        "Share of answers the model agrees with that get the prompt anyway, so a prompt does not mean 'you are wrong' and the effect of being asked can be measured",
        type="number", default=0.03, category=AI,
    ),
    "decision_assist.second_look.max_rate": _D(
        'Most an annotator is prompted, as a share of their answers',
        type="number", default=0.15, category=AI,
    ),
    "decision_assist.source.endpoint_type": _D(
        'systemone (hosted Jev, OpenJev, laya-serve) or laya (in-process)',
        type="string", category=AI,
    ),
    "decision_assist.source.base_url": _D(
        "The systemone server's root, e.g. http://localhost:3000",
        type="string", category=AI,
    ),
    "decision_assist.source.model": _D(
        'Model name, e.g. openjev or jev-latest. Default convaiinnovations/laya for laya, jev-latest for systemone',
        type="string", category=AI,
    ),
    "decision_assist.source.calibration": _D(
        "A decision-calibrate run's calibration.json, relative to task_dir",
        type="string", category=AI,
    ),
    "decision_assist.source.api_key_env": _D(
        'Environment variable holding the API key (hosted Jev); the key never goes in the config',
        type="string", category=AI,
    ),
    "decision_assist.source.timeout": _D(
        'Seconds to wait for an answer',
        type="number", default=30, category=AI,
    ),
    "decision_assist.source.state_key": _D(
        "Name the item text is sent under in the request's state",
        type="string", default='text', category=AI,
    ),
    "decision_assist.source.device": _D(
        'Laya only: cpu, mps or cuda',
        type="string", category=AI,
    ),
    "decision_assist.source.max_options": _D(
        "Most options per question the server accepts, when it differs from the model's known limit",
        type="integer", category=AI,
    ),
    "calibration": _D(
        "Agreement drift tracking and the re-calibration prompt on /admin/iaa. "
        "Agreement is scored per time window so a fall in recent work is "
        "visible, instead of averaging into one whole-project number",
        type="object", category=QC, see_also=("num_annotators_per_item",),
    ),
    "calibration.enabled": _D(
        "Compute the agreement timeline. Costs one extra IAA pass per window, "
        "so it can be turned off on very large projects",
        type="boolean", default=True, category=QC,
    ),
    "calibration.windows": _D(
        "How many time windows the timeline is cut into",
        type="integer", default=6, category=QC,
    ),
    "calibration.window_by": _D(
        "'count' gives every window the same number of items, 'time' the same "
        "duration. Equal-count is the default because a study that ran in "
        "bursts leaves equal-duration windows empty, and an empty window has "
        "no agreement rather than low agreement",
        type="string", default="count", category=QC,
    ),
    "calibration.drop_threshold": _D(
        "Relative fall below the project baseline that raises the "
        "re-calibration prompt, e.g. 0.15 for 15%",
        type="number", default=0.15, category=QC,
    ),
    "judge_alignment": _D(
        "LLM-as-judge alignment: score items with a judge, compare against the "
        "humans, and track the agreement across prompt versions",
        type="object", category=AGENT_EVAL, see_also=("judge_calibration", "ai_support"),
    ),
    "judge_alignment.enabled": _D(
        "Turn the judge on", type="boolean", default=False, category=AGENT_EVAL,
    ),
    "judge_alignment.ai_support": _D(
        "Endpoint the judge uses; falls back to the global ai_support block. "
        "Several evaluators read this same override",
        type="object", category=AGENT_EVAL, see_also=("ai_support",),
    ),
    "judge_alignment.schemas": _D(
        "Per-scheme judge settings, keyed by scheme name. The keys present are "
        "also an allow-list: only radio, select and likert schemes named here "
        "get judged. Omit it to judge every categorical scheme",
        type="object", category=AGENT_EVAL,
    ),
    "judge_alignment.few_shot": _D(
        "Few-shot examples added to the judge prompt",
        type="object", category=AGENT_EVAL,
    ),
    "judge_alignment.inline": _D(
        "Show the judge's prediction beside the item while annotating. "
        "`enabled` turns it on; without `compute_on_demand` it only shows "
        "predictions an admin already ran",
        type="object", category=AGENT_EVAL,
    ),
    "judge_calibration": _D(
        "Judge calibration: auto-label a sample with one or more judges, have "
        "humans re-label the same items blind, and report the agreement and "
        "calibration curve",
        type="object", category=AGENT_EVAL, see_also=("judge_alignment",),
    ),
    "judge_calibration.enabled": _D(
        "Register the calibration surface", type="boolean", default=False,
        category=AGENT_EVAL,
    ),
    "judge_calibration.prompt": _D(
        "Prompt given to the judge", type="string", default="", category=AGENT_EVAL,
    ),
    "judge_calibration.models": _D(
        "Judge models to run and compare", type="array", category=AGENT_EVAL,
    ),
    "judge_calibration.k_samples": _D(
        "Samples per item, used to measure the judge's own consistency",
        type="integer", default=5, category=AGENT_EVAL,
    ),
    "judge_calibration.max_items": _D(
        "Hard cap on items labeled", type="integer", category=AGENT_EVAL,
    ),
    "judge_calibration.fraction": _D(
        "Fraction of the corpus to label, as an alternative to max_items",
        type="number", category=AGENT_EVAL,
    ),
    "judge_calibration.sampling": _D(
        "How the calibration sample is drawn: strategy (random), stratify_by, "
        "sample_size (200), seed (42)",
        type="object", category=AGENT_EVAL,
    ),
    "judge_calibration.human": _D(
        "The human side: num_raters (1) and how gold is formed (`gold`, single "
        "by default)",
        type="object", category=AGENT_EVAL,
    ),
    "judge_calibration.schemas": _D(
        "Schemes to calibrate", type="array", category=AGENT_EVAL,
    ),
    "judge_calibration.calibration": _D(
        "Calibration-curve settings; `n_bins` defaults to 10",
        type="object", category=AGENT_EVAL,
    ),
    "judge_calibration.output": _D(
        "Where the report goes: `dir` (judge_calibration_output) and a `files` "
        "block naming the labels, JSON report and HTML report",
        type="object", category=AGENT_EVAL,
    ),
    "judge_calibration.state_dir": _D(
        "Run state directory. Unset it is .judge_calibration under the output "
        "directory",
        type="string", category=AGENT_EVAL,
    ),
    "cot_segmentation": _D(
        "Split a long chain-of-thought string into labelable steps once, at "
        "load time, so the cot_trace display and the process_reward scheme read "
        "the same cached list",
        type="object", category=AGENT_EVAL,
    ),
    "cot_segmentation.source_key": _D(
        "Item field holding the reasoning string. Required whenever the block "
        "is present",
        type="string", required=False, category=AGENT_EVAL, example="reasoning",
    ),
    "cot_segmentation.target_key": _D(
        "Item field the step list is written to. Point the display's and "
        "scheme's `steps_key` at this",
        type="string", default="cot_steps", category=AGENT_EVAL,
    ),
    "cot_segmentation.strategy": _D(
        "How to split: blank_line, numbered, markers, sentence, llm, or auto. "
        "llm needs an ai_support or judge_alignment endpoint and falls back to "
        "the heuristics if it cannot reach one",
        type="string", default="auto", category=AGENT_EVAL,
        see_also=("ai_support", "judge_alignment"),
    ),
    "cot_segmentation.min_step_chars": _D(
        "Steps shorter than this are merged into the previous one",
        type="integer", category=AGENT_EVAL,
    ),
    "cot_segmentation.max_steps": _D(
        "Hard cap on steps per item, which keeps pathological input from reaching "
        "the UI",
        type="integer", category=AGENT_EVAL,
    ),
    "cot_segmentation.markers": _D(
        "Separator strings for the markers strategy",
        type="array", category=AGENT_EVAL,
    ),
    "cot_segmentation.sentences_per_step": _D(
        "Sentences grouped into one step by the sentence strategy",
        type="integer", category=AGENT_EVAL,
    ),
    "cot_segmentation.llm_max_chars": _D(
        "Characters of reasoning sent to the model under the llm strategy",
        type="integer", category=AGENT_EVAL,
    ),

    # ---------------------------------------------------------- incentives --
    "incentives": _D(
        "Bonus payments for price_list, bdm and belief_elicitation answers. "
        "Computed after the participant finishes, from the stored answers, by "
        "the `incentives` export and the admin route "
        "/admin/api/crowd/incentive_bonuses; never paid automatically",
        type="object", category=INTEG, see_also=("crowdsourcing",),
    ),
    "incentives.enabled": _D(
        "Compute bonuses: turns on the `incentives` export and the admin "
        "route",
        type="boolean", default=False, category=INTEG,
    ),
    "incentives.currency": _D(
        "Currency label written to bonuses.csv. Prolific pays in the study's "
        "own currency",
        type="string", default="USD", category=INTEG,
    ),
    "incentives.rules": _D(
        "One rule per paid scheme: `scheme`, `method` (mpl_random_row, bdm or "
        "bsr), an optional `name`, and the method's keys -- bdm: `endowment`, "
        "`draw: {min, max, step}` or `price_field`, `item_value` or "
        "`value_field`; bsr: `prize` and `outcome_field` or `outcome`",
        type="array", category=INTEG,
    ),
    "incentives.pay": _D(
        "one_random_item pays one decision drawn at random from all of a "
        "participant's paid decisions; all (or its alias sum) pays the sum "
        "of every decision",
        type="string", default="one_random_item", category=INTEG,
    ),
    "incentives.max_bonus": _D(
        "Upper limit on one participant's bonus. A capped total is marked in "
        "bonuses.csv",
        type="number", category=INTEG,
    ),
    "incentives.seed": _D(
        "Private text mixed into every draw. Without it the draws follow from "
        "the user id and rule name alone, which anyone with the code could "
        "compute in advance; keep it out of public repositories",
        type="string", category=INTEG,
    ),
    "incentives.only_finished": _D(
        "Draw and pay only for participants who reached the end of the study",
        type="boolean", default=True, category=INTEG,
    ),

    # ------------------------------------------------------------ schedule --
    "schedule": _D(
        "Sessions after the regular flow: waves, experience-sampling prompts "
        "and Delphi rounds, computed per participant at enrolment (when they "
        "finish the regular flow). See docs/workflow/scheduling.md",
        type="object", category=WORKFLOW, see_also=("notifications",),
    ),
    "schedule.timezone": _D(
        "IANA time zone used when the participant's browser reports none",
        type="string", default="UTC", category=WORKFLOW, example="Europe/London",
    ),
    "schedule.seed": _D(
        "Text mixed into the random prompt times, so a plan can be recomputed",
        type="string", default="", category=WORKFLOW,
    ),
    "schedule.poll_seconds": _D(
        "How often the background loop sends due messages and closes rounds",
        type="number", default=30, category=WORKFLOW, minimum=1, maximum=3600,
    ),
    "schedule.scheduler": _D(
        "Run the background loop. Off, nothing is sent until an admin presses "
        "Send due messages now (or calls /admin/api/schedule/tick)",
        type="boolean", default=True, category=WORKFLOW,
    ),
    "schedule.waves": _D(
        "Follow-up sessions: name, title, offset (after enrolment), optional at "
        "(local clock time), window, questions or questions_file, reminders, "
        "completion_code, intro",
        type="array", category=WORKFLOW,
    ),
    "schedule.experience_sampling": _D(
        "Repeated short prompts: days, start_day, daily_window, signal "
        "{per_day, min_gap} or interval {every} / {times}, expires_after, "
        "questions or questions_file, reminders. See "
        "docs/workflow/experience_sampling.md",
        type="object", category=WORKFLOW,
    ),
    "schedule.delphi": _D(
        "Delphi rounds: items or items_file, scale, comments, max_rounds, "
        "round_length, gap, start, stop {iqr_at_most, median_change_at_most, "
        "changed_share_below}, min_panel, reminders. See docs/workflow/delphi.md",
        type="object", category=WORKFLOW,
    ),
    "notifications": _D(
        "Messages for scheduled sessions: channels (log, smtp, twilio, "
        "prolific), base_url, dry_run, contact consent and templates. "
        "Credentials come from environment variables only",
        type="object", category=INTEG, see_also=("schedule",),
    ),
    "notifications.dry_run": _D(
        "Render and log every message without delivering it",
        type="boolean", default=False, category=INTEG,
    ),
    "notifications.base_url": _D(
        "Public address used in resume links. Required for any channel other "
        "than log unless dry_run is on",
        type="string", category=INTEG, example="https://study.example.org",
    ),
    "notifications.channels": _D(
        "List of channels: {type: log}, {type: smtp, host, port, security, "
        "from, username_env, password_env}, {type: twilio, account_sid_env, "
        "auth_token_env, from_number or messaging_service_sid_env}, "
        "{type: prolific, token_env, study_id}",
        type="array", category=INTEG,
    ),
    "notifications.contact": _D(
        "consent {question, value}: the phase-page question whose answer allows "
        "contact (required with any channel); delete_after_study (default true)",
        type="object", category=INTEG,
    ),
    "notifications.templates": _D(
        "Override subject/body per message kind (before_open, open, reminder, "
        "prompt, delphi_round) with {study}, {session}, {opens}, {closes}, "
        "{time_left}, {link}, {stop_link}",
        type="object", category=INTEG,
    ),

    # ------------------------------------------------------------- internal --
    "config_file": _D(
        "Path to the config file being run. Written by the loader from the "
        "command line, not something to set yourself; task_dir falls back to "
        "its directory",
        type="string", category=SERVER, see_also=("task_dir",),
    ),
}

# visual_ai_config takes the same keys as ai_config (one key set in
# config_module), so its entries are ai_config's, for the visual endpoint.
for _path, _doc in list(CONFIG_KEY_DOCS.items()):
    if _path.startswith("ai_support.ai_config."):
        _visual = "ai_support.visual_ai_config." + _path[len("ai_support.ai_config."):]
        CONFIG_KEY_DOCS.setdefault(_visual, dataclasses.replace(
            _doc, summary=_doc.summary + " (for the visual endpoint)"))
del _path, _doc


def get_key_doc(path: str) -> Optional[ConfigKeyDoc]:
    """Documentation for one dotted config path, or None if undocumented."""
    return CONFIG_KEY_DOCS.get(path)


def iter_key_docs() -> Iterator[Tuple[str, ConfigKeyDoc]]:
    """Every documented path, in sorted order."""
    for path in sorted(CONFIG_KEY_DOCS):
        yield path, CONFIG_KEY_DOCS[path]


def documented_paths() -> set:
    """The set of dotted paths this table covers."""
    return set(CONFIG_KEY_DOCS)


def json_schema_type(doc: ConfigKeyDoc):
    """The `type` value to emit in JSON Schema: a string, a list, or None."""
    if not doc.type or doc.type == "any":
        return None
    parts = [p.strip() for p in doc.type.split("|") if p.strip()]
    if not parts:
        return None
    return parts[0] if len(parts) == 1 else parts


def category_for(path: str, fallback: str = "Other") -> str:
    """Category a key belongs to, for the generated reference."""
    doc = CONFIG_KEY_DOCS.get(path)
    return doc.category if doc else fallback
