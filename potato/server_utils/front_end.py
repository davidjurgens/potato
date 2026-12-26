"""
Handle all front-end related functionalities.
"""

import base64
import os
import logging
import json
import re
import hashlib
from collections import OrderedDict

#add local module
from pathlib import Path
import sys
path_root = Path(__file__).parents[2]
sys.path.append(str(path_root))

from potato.server_utils.config_module import config
from potato.server_utils.schemas.registry import schema_registry
from potato.server_utils.schemas.keybinding_allocator import allocate_keybindings

logger = logging.getLogger(__name__)


def bundled_template_dir() -> str:
    """The `templates/` directory shipped with this package.

    Derived from THIS module's `__file__`, deliberately, rather than from
    `potato.__path__` or `importlib.resources.files("potato")`. A leftover
    directory called `potato` with no `__init__.py` earlier on the path makes
    the top-level name resolve to a namespace package: `potato.__path__` then
    points at the leftover while every submodule still loads from the real
    checkout through the editable finder. On the machine this was written on
    that leftover contains a `templates/` directory two months older than the
    code that would read it, and nothing would say so -- the pages would just
    be wrong.

    One definition because the path was written out twice and the two must not
    drift. tests/unit/test_template_dir_not_from_namespace_path.py pins it.
    """
    return os.path.normpath(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "templates"))


from potato.server_utils.generated_templates import (  # noqa: E402
    generated_template_name, resolve_generated_templates_dir)


# TODO: Move this to config.yaml files
# Items which will be displayed in the popup statistics sidebar
STATS_KEYS = {
    "Annotated instances": "Annotated instances",
    "Total working time": "Total working time",
    "Average time on each instance": "Average time on each instance",
    "Agreement": "Agreement",
}

# Default name for the generated annotation layout file
DEFAULT_ANNOTATION_LAYOUT_SUBDIR = "layouts"
DEFAULT_ANNOTATION_LAYOUT_FILENAME = "task_layout.html"


SUPPORTED_HEADER_LOGO_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.gif', '.svg', '.ico', '.webp'}
EXTENSION_TO_MIME = {
    '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
    '.gif': 'image/gif', '.svg': 'image/svg+xml', '.ico': 'image/x-icon',
    '.webp': 'image/webp',
}


def resolve_header_logo_src(config: dict) -> str:
    """
    Resolve the ``header_logo`` config value into a src URL for an ``<img>`` tag.

    - If not configured, returns ``""``.
    - If the value is an HTTP(S) URL, returns it directly.
    - Otherwise, reads the local file, base64-encodes it, and returns a data URL.

    Returns:
        A URL string suitable for ``<img src="...">``, or ``""`` if not configured.
    """
    logo_path = config.get("header_logo")
    if not logo_path:
        return ""

    # Pass through external URLs
    if logo_path.startswith(("http://", "https://")):
        return logo_path

    try:
        resolved = resolve_project_asset_path(config, logo_path)
    except FileNotFoundError:
        logger.warning("header_logo file not found: %s", logo_path)
        return ""

    ext = os.path.splitext(resolved)[1].lower()
    if ext not in SUPPORTED_HEADER_LOGO_EXTENSIONS:
        logger.warning("header_logo has unsupported extension '%s' (supported: %s)",
                        ext, ', '.join(sorted(SUPPORTED_HEADER_LOGO_EXTENSIONS)))
        return ""

    mime = EXTENSION_TO_MIME[ext]
    with open(resolved, "rb") as f:
        encoded = base64.b64encode(f.read()).decode("ascii")

    return f"data:{mime};base64,{encoded}"


def resolve_project_asset_path(config: dict, relative_path: str) -> str:
    """
    Resolve a project-relative asset path using the config file directory as base.

    Args:
        config: The configuration dict (must contain ``__config_file__``)
        relative_path: The path as specified in the config (absolute or relative)

    Returns:
        Absolute path to the resolved file

    Raises:
        FileNotFoundError: If the file does not exist at the resolved path
    """
    if os.path.isabs(relative_path) and os.path.exists(relative_path):
        return relative_path

    if os.path.exists(relative_path):
        return os.path.abspath(relative_path)

    # Resolve relative to the config file's directory
    config_file = config.get("__config_file__", "")
    if config_file:
        real_path = os.path.realpath(config_file)
        dir_path = os.path.dirname(real_path)
        abs_path = os.path.join(dir_path, relative_path)
        if os.path.exists(abs_path):
            return abs_path

    raise FileNotFoundError(f"Project asset file not found: {relative_path}")


def load_project_base_css_html(config: dict) -> str:
    """
    Load the project-level ``base_css`` file and return it wrapped in a ``<style>`` tag.

    If ``base_css`` is not configured, returns an empty string.

    Args:
        config: The configuration dict

    Returns:
        HTML ``<style>`` block, or empty string
    """
    css_path = config.get("base_css")
    if not css_path:
        return ""

    resolved = resolve_project_asset_path(config, css_path)
    with open(resolved, "rt", encoding="utf-8") as f:
        css_content = f.read()

    return f'<style id="potato-project-base-css">\n{css_content}\n</style>'


def _stringify_dict_keys(value):
    """
    Recursively convert all dict keys to strings so the structure can be
    JSON-serialized with ``sort_keys=True``.

    YAML 1.1 parses unquoted ``yes``/``no``/``true``/``false`` as booleans, so a
    config dict can end up with mixed key types (e.g. ``str`` and ``bool``).
    ``json.dumps(..., sort_keys=True)`` then raises ``TypeError`` because it
    cannot order keys of different types. Coercing keys to strings up front
    makes hashing robust regardless of how the config was authored or merged.
    """
    if isinstance(value, dict):
        return {str(k): _stringify_dict_keys(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_stringify_dict_keys(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_stringify_dict_keys(v) for v in value)
    return value


def compute_config_md5(config):
    """
    Compute MD5 hash of the config dict for template invalidation.
    """
    # Remove unserializable fields if needed
    config_copy = {k: v for k, v in config.items() if k not in ['__config_file__', 'site_file']}
    normalized = _stringify_dict_keys(config_copy)
    config_str = json.dumps(normalized, sort_keys=True, default=str)
    return hashlib.md5(config_str.encode('utf-8')).hexdigest()


def generate_annotation_layout_file(config: dict, annotation_schemes: list[dict], layout_name: str = None) -> str:
    """
    Generate a dedicated annotation layout file in the task directory under layouts/task_layout.html.
    If layout_name is provided, uses task_layout_{layout_name}.html instead.
    """
    task_dir = config.get("task_dir")
    if not task_dir:
        raise ValueError("task_dir is required in config to generate annotation layout file")

    # Ensure task directory and layouts subdirectory exist
    layout_dir = os.path.join(task_dir, DEFAULT_ANNOTATION_LAYOUT_SUBDIR)
    if not os.path.exists(layout_dir):
        os.makedirs(layout_dir)

    # Generate the layout file path
    filename = f"task_layout_{layout_name}.html" if layout_name else DEFAULT_ANNOTATION_LAYOUT_FILENAME
    layout_file_path = os.path.join(layout_dir, filename)

    # Generate the HTML layout content
    schema_layouts = ""
    all_keybindings = []

    for annotation_scheme in annotation_schemes:
        schema_layout, keybindings = generate_schematic(annotation_scheme)
        schema_layouts += schema_layout + "\n"
        all_keybindings.extend(keybindings)

    # Compute combined hash (config + schema content) for cache invalidation
    config_hash = compute_config_md5(config)
    schema_content_hash = hashlib.md5()
    schema_content_hash.update(schema_layouts.encode('utf-8'))
    combined_hash = f"{config_hash}_{schema_content_hash.hexdigest()}"

    # Create the layout HTML content with combined hash at the top
    layout_content = f"""<!-- CONFIG_HASH: {combined_hash} -->
<!-- Generated annotation layout file -->
<!-- This file was automatically generated based on the annotation schemes in your config -->
<!-- You can customize this file to modify the layout of your annotation interface -->
<!-- Changes to this file will be preserved across server restarts -->

<div class=\"annotation_schema\">
{schema_layouts}
</div>
"""

    # Write the layout file
    with open(layout_file_path, "wt", encoding="utf-8") as outf:
        outf.write(layout_content)

    logger.info(f"Generated annotation layout file: {layout_file_path}")
    return layout_file_path


def get_or_generate_annotation_layout(config: dict, annotation_schemes: list[dict], layout_name: str = None) -> str:
    """
    Get the annotation layout file path, generating it if it doesn't exist or if the config hash has changed.
    If layout_name is provided, uses task_layout_{layout_name}.html instead.
    """
    task_dir = config.get("task_dir")
    if not task_dir:
        raise ValueError("task_dir is required in config")
    layout_dir = os.path.join(task_dir, DEFAULT_ANNOTATION_LAYOUT_SUBDIR)
    filename = f"task_layout_{layout_name}.html" if layout_name else DEFAULT_ANNOTATION_LAYOUT_FILENAME
    layout_file_path = os.path.join(layout_dir, filename)

    config_hash = compute_config_md5(config)

    # Also hash the actual generated schema content to detect code changes
    # (e.g., if bws.py changes separators, the config hash won't change but the output will)
    # NOTE: must match the concatenation format used in generate_annotation_layout_file
    # (each layout followed by "\n") so hashes are consistent
    schema_content_hash = hashlib.md5()
    schema_layouts = ""
    for annotation_scheme in annotation_schemes:
        layout_html, _ = generate_schematic(annotation_scheme)
        schema_layouts += layout_html + "\n"
    schema_content_hash.update(schema_layouts.encode('utf-8'))
    combined_hash = f"{config_hash}_{schema_content_hash.hexdigest()}"

    # Check if the layout file already exists and if the hash matches
    if os.path.exists(layout_file_path):
        with open(layout_file_path, "rt", encoding="utf-8") as f:
            for _ in range(2):  # Only need to check the first two lines
                line = f.readline()
                if line.startswith("<!-- CONFIG_HASH:"):
                    file_hash = line.strip().split(":", 1)[1].replace('-->', '').strip()
                    if file_hash == combined_hash:
                        logger.info(f"Using existing annotation layout file: {layout_file_path} (hash match)")
                        return layout_file_path
                    else:
                        logger.info(f"Hash mismatch (config or schema code changed), regenerating: {layout_file_path}")
                    break

    # Generate the layout file if it doesn't exist or hash mismatches
    logger.info(f"Annotation layout file not found or hash mismatch, generating: {layout_file_path}")
    return generate_annotation_layout_file(config, annotation_schemes, layout_name=layout_name)


def generate_schematic(annotation_scheme):
    """
    Based on the task's yaml configuration, generate the full HTML site needed
    to annotate the tasks's data.

    Uses the schema registry to look up the generator function for the
    annotation type.
    """
    # Ensure annotation_id is set before any schema generator runs.
    # This is the single bottleneck before all generators, so it serves as a
    # safety net for any caller that doesn't pre-assign annotation_id.
    if "annotation_id" not in annotation_scheme:
        annotation_scheme["annotation_id"] = 0

    # Turn-level schemes render inline per-turn widgets inside the display
    # instead of a full form here; the form area only gets a compact anchor
    # block holding the hidden annotation-data-input (persistence carrier).
    if annotation_scheme.get("turn_level"):
        from potato.server_utils.turn_annotations import generate_turn_level_anchor_layout
        return generate_turn_level_anchor_layout(annotation_scheme)

    # Session-level schemes are scored on the /sessions page (stored in the
    # case_annotations table), never on the per-instance form — emit only an
    # informational note so the layout stays coherent. No annotation-form /
    # annotation-input markup, so the persistence pipeline and required-field
    # validation both skip it.
    if annotation_scheme.get("session_level"):
        import html as _html
        note = (
            '<div class="session-level-note" data-schema-name="{name}" '
            'style="font-size:0.85rem;color:#6b7280;border:1px dashed #d1d5db;'
            'border-radius:6px;padding:0.4rem 0.7rem;margin:0.3rem 0;">'
            '{desc} &mdash; scored per session on the '
            '<a href="/sessions">Sessions</a> page</div>'
        ).format(
            name=_html.escape(annotation_scheme["name"], quote=True),
            desc=_html.escape(str(annotation_scheme.get(
                "description", annotation_scheme["name"]))),
        )
        return note, []

    # Figure out which kind of tasks we're doing and build the input frame
    annotation_type = annotation_scheme["annotation_type"]

    # Use the schema registry to get the generator
    return schema_registry.generate(annotation_scheme)


def nav_keybindings(config):
    """The arrow keys that change the item, as the shortcut table lists them.
    In a right-to-left interface (ui_language html_dir: rtl) the item before
    is to the right, so the arrows swap, as annotation.js swaps them."""
    try:
        from potato.server_utils.i18n import UI_LANG_DEFAULTS, resolve_ui_language
        rtl = resolve_ui_language(config.get("ui_language"), UI_LANG_DEFAULTS).get("html_dir") == "rtl"
    except Exception:  # noqa: BLE001 - an unreadable ui_language is reported elsewhere
        rtl = False
    if rtl:
        return [("&#8594;", "Move backward"), ("&#8592;", "Move forward")]
    return [("&#8592;", "Move backward"), ("&#8594;", "Move forward")]


def bound_keys_script(keybindings):
    """A script that lists every shortcut key the page's schemes configure.

    keyboard-layout.js gives a key typed on a non-Latin layout ("ф") the
    letter of the same key on a US layout ("a"), unless the page binds the
    layout's own letter. Many widgets read their keys from config rather
    than from a data-key attribute, so the page names them here. The JSON is
    escaped so nothing in it can close the script or open a Jinja tag.
    """
    keys = sorted({str(key) for key, _ in keybindings if key not in (None, "")})
    payload = (json.dumps(keys, ensure_ascii=True)
               .replace("<", "\\u003c").replace("{", "\\u007b").replace("}", "\\u007d"))
    return f"\n<script>window.potatoBoundKeys = {payload};</script>\n"


def generate_keybindings_sidebar(config, keybindings, horizontal=False):
    """
    Generate an HTML layout for the end-user of the keybindings for the current
    task. The layout is intended to be displayed in a side bar or on the annotation page if fixed_keybinding_layout.html is used as the layout
    """
    if config.get("horizontal_key_bindings"):
        horizontal = True

    if not keybindings:
        return ""

    if horizontal:
        keybindings = [[it[0], it[1].split(":")[-1]] for it in keybindings]
        lines = list(zip(*keybindings))
        layout = '<table style="border:1px solid black;margin-left:auto;margin-right:auto;text-align: center;">'
        for line in lines:
            layout += (
                "<tr>"
                + "".join(["<td>&nbsp;&nbsp;%s&nbsp;&nbsp;</td>" % it for it in line])
                + "</tr>"
            )
        layout += "</table>"

    else:
        layout = "<table><tr><th>Key</th><th>Description</th></tr>"
        for key, desc in keybindings:
            layout += '<tr><td style="text-align: center;">%s</td><td>%s</td></tr>' % (key, desc)
        layout += "</table>"

    return layout


def generate_statistics_sidebar(statistics):
    """
    Generate an HTML layout for the end-user of the statistics for the current
    task. The layout is intended to be displayed in a side bar
    """
    layout = "<table><tr><th> </th><th> </th></tr>"
    for key in statistics:
        desc = "{{statistics_nav['%s']}}" % statistics[key]
        layout += '<tr><td style="text-align: center;">%s</td><td>%s</td></tr>' % (key, desc)
    layout += "</table>"
    return layout


def generate_annotation_html_template(config: dict) -> str:
    """
    Generates the full HTML file in site/ for annotating this tasks data,
    combining the various templates with the annotation specification in
    the yaml file and returns the path to the HTML template for this
    annotation task.
    """
    logger.info("Generating anntotation site at %s" % config["site_dir"])

    #
    # Stage 1: Construct the core HTML file devoid the annotation-specific content
    #

    # Use hardcoded template paths - no longer configurable
    template_dir = bundled_template_dir()
    html_template_file = os.path.join(template_dir, 'base_template_v2.html')
    header_file = os.path.join(template_dir, 'header.html')

    logger.debug(f"Reading html annotation template: {html_template_file}")

    if not os.path.exists(html_template_file):
        raise FileNotFoundError("html_template_file not found: %s" % html_template_file)

    with open(html_template_file, "rt", encoding="utf-8") as file_p:
        html_template = "".join(file_p.readlines())

    # Load the header content we'll stuff in the template, which has scripts
    # and assets we'll need
    logger.debug("Reading html header %s" % header_file)

    if not os.path.exists(header_file):
        raise FileNotFoundError("header_file not found: %s" % header_file)

    with open(header_file, "rt", encoding="utf-8") as file_p:
        header = "".join(file_p.readlines())

    html_template = html_template.replace("{{ HEADER }}", header)

    if config.get("hide_navbar"):
        html_template = html_template.replace(
            '<div class="navbar-nav">', '<div class="navbar-nav" hidden>'
        )

    # Codebook bridge: schemes with `codebook: true` get their labels
    # from the project's mutable codebook (seeded from YAML on first
    # run). Single chokepoint before any scheme HTML is generated, in
    # both the CLI and WSGI-factory init paths.
    try:
        from potato.codebook.schema_bridge import apply_codebook_to_schemes
        apply_codebook_to_schemes(config)
    except Exception as e:
        logger.warning(f"Codebook schema bridge skipped: {e}")

    # Grab the annotation schemes
    annotation_schemes = config["annotation_schemes"]
    logger.debug("Saw %d annotation scheme(s)" % len(annotation_schemes))

    # Check if we're using the new API-based template that generates forms dynamically
    is_api_template = "base_template_v2.html" in html_template_file

    # Custom task_layout file (shared across all cohorts if set).
    task_layout_file = config.get("task_layout")

    # Add in a codebook link if the admin specified one (schema-independent).
    codebook_html = ""
    if len(config.get("annotation_codebook_url", "")) > 0:
        annotation_codebook = config["annotation_codebook_url"]
        codebook_html = '<a href="{{annotation_codebook_url}}" class="nav-item nav-link">Annotation Codebook</a>'
        codebook_html = codebook_html.replace("{{annotation_codebook_url}}", annotation_codebook)

    # Usually a "generated" subdirectory of the templates directory, but not
    # when the package is installed read-only (an ordinary pip install run by a
    # non-root user, or a container). The resolver picks a writable location and
    # the Flask template loader consults the same one.
    generated_dir = resolve_generated_templates_dir(config["site_dir"])

    def _bake_site_template(schemes_for_layout, site_suffix=None):
        """Bake a full site template for a given scheme list.

        ``schemes_for_layout`` is mutated in place (annotation_id / keybinding
        allocation), so callers pass deep copies for cohorts to avoid clobbering
        the global schemes or one another. Returns the generated site file name.
        """
        # insert annotation id to each of the schemes
        for idx, annotation_scheme in enumerate(schemes_for_layout):
            annotation_scheme["annotation_id"] = idx

        # Pre-allocate non-conflicting keybindings across all schemas
        allocation = allocate_keybindings(schemes_for_layout)
        for annotation_scheme in schemes_for_layout:
            name = annotation_scheme.get("name", "")
            if name in allocation:
                annotation_scheme["_allocated_keys"] = allocation[name]

        # Keep track of all the keybindings we have
        all_keybindings = nav_keybindings(config)

        if task_layout_file:
            # User provided a custom task layout file (shared by all cohorts).
            logger.info(f"Using custom task layout file: {task_layout_file}")
            resolved_layout = resolve_project_asset_path(config, task_layout_file)
            with open(resolved_layout, "rt", encoding="utf-8") as f:
                task_html_layout = "".join(f.readlines())
            for annotation_scheme in schemes_for_layout:
                _, keybindings = generate_schematic(annotation_scheme)
                all_keybindings.extend(keybindings)
        else:
            # Use the dedicated annotation layout file system (auto-generated).
            try:
                layout_file_path = get_or_generate_annotation_layout(
                    config, schemes_for_layout, layout_name=site_suffix
                )
                with open(layout_file_path, "rt", encoding="utf-8") as f:
                    task_html_layout = "".join(f.readlines())
                for annotation_scheme in schemes_for_layout:
                    _, keybindings = generate_schematic(annotation_scheme)
                    all_keybindings.extend(keybindings)
            except Exception as e:
                logger.warning(f"Failed to use dedicated layout file: {e}. Falling back to inline generation.")
                schema_layouts = ""
                for annotation_scheme in schemes_for_layout:
                    schema_layout, keybindings = generate_schematic(annotation_scheme)
                    schema_layouts += schema_layout + "\n"
                    all_keybindings.extend(keybindings)
                if is_api_template:
                    task_html_layout = schema_layouts
                else:
                    task_html_layout = f'<div class="annotation_schema">{schema_layouts}</div>'

        # Swap in the task's layout and the rest of the task-specific variables
        tmpl = html_template.replace(
            "{{ TASK_LAYOUT }}", task_html_layout + bound_keys_script(all_keybindings))
        tmpl = tmpl.replace("{{annotation_codebook}}", codebook_html)
        tmpl = tmpl.replace("{{annotation_task_name}}", config["annotation_task_name"])
        if is_api_template:
            tmpl = tmpl.replace("{{ debug | tojson | safe }}", str(config.get("debug", False)).lower())

        keybindings_desc = generate_keybindings_sidebar(config, all_keybindings)
        tmpl = tmpl.replace("{{keybindings}}", keybindings_desc)
        statistics_layout = generate_statistics_sidebar(STATS_KEYS)
        tmpl = tmpl.replace("{{statistics_nav}}", statistics_layout)

        # Site file name: project + study tag + template basename, plus cohort
        # suffix. The tag keeps two studies with one task name apart.
        site_name = generated_template_name(
            config, os.path.basename(html_template_file), "-")
        if site_suffix:
            site_name += "-" + site_suffix

        output_html_fname = os.path.join(generated_dir, site_name)
        config_hash = compute_config_md5(config)
        html_template_with_hash = f"<!-- CONFIG_HASH: {config_hash} -->\n{tmpl}"
        with open(output_html_fname, "wt", encoding="utf-8") as outf:
            outf.write(html_template_with_hash)
        logger.debug("writing annotation html to %s" % output_html_fname)
        return site_name

    # Default site file uses the global annotation schemes.
    site_name = _bake_site_template(annotation_schemes)

    # Cache this path as a shortcut to figure out which page to render
    config["site_file"] = site_name

    # Per-cohort site files: one per cohort that binds its own scheme set. Each
    # gets a deep copy so annotation_id/keybinding mutations stay isolated.
    try:
        from potato.server_utils.cohort_schemes import get_cohort_scheme_resolver
        resolver = get_cohort_scheme_resolver()
        cohort_schemes = resolver.deep_copy_cohort_schemes()
        if cohort_schemes:
            if task_layout_file:
                logger.warning(
                    "Per-cohort schemes with a custom task_layout are not "
                    "differentiated (all cohorts share the custom layout)."
                )
            cohort_site_files = {}
            for cohort_name, schemes in cohort_schemes.items():
                suffix = resolver.layout_name_for_cohort(cohort_name)
                cohort_site_files[cohort_name] = _bake_site_template(schemes, site_suffix=suffix)
            config["cohort_site_files"] = cohort_site_files
            logger.info(f"Generated {len(cohort_site_files)} per-cohort site template(s)")
    except Exception as e:
        logger.warning(f"Per-cohort site template generation skipped: {e}")

    return site_name

def get_html(fname: str, config: dict):
    """
    Returns the content of an HTML file, looking for alternative locations relative
    to the config file if the path is relative.
    """
    if not os.path.exists(fname):

        real_path = os.path.realpath(config["__config_file__"])
        dir_path = os.path.dirname(real_path)
        abs_html_template_file = dir_path + "/" + fname

        if not os.path.exists(abs_html_template_file):
            raise FileNotFoundError("html file not found: %s" % fname)
        else:
            fname = abs_html_template_file

    with open(fname, "rt", encoding="utf-8") as f:
        html = "".join(f.readlines())
    return html

def generate_core_task_html(config: dict,
                            annotation_schemas: list[dict]) -> str:
    """
    Generates the HTML layout for the core annotation task for
    all the annotation-specific content and returns the HTML layout.
    """
    schema_layouts = ""
    task_html_layout = ""
    for annotation_scheme in annotation_schemas:

        schema_layout, keybindings = generate_schematic(annotation_scheme)
        schema_layouts += schema_layout + "<br>" + "\n"

        cur_task_html_layout = task_html_layout.replace(
            "{{annotation_schematic}}", schema_layouts
        )

    # Swap in the task's layout
    return cur_task_html_layout


def generate_html_from_schematic(annotation_schemas: list[dict],
                                 allow_jumping_to_id: bool,
                                 hide_navbar: bool,
                                 phase_name: str,
                                 config: dict,
                                 task_layout_file: str = None):
    """
    Generates the full HTML file in site/ for annotating this tasks data,
    combining the various templates with the annotation specification in
    the yaml file.
    """
    #
    # Stage 1: Construct the core HTML file devoid the annotation-specific content
    #

    # Use hardcoded template paths - no longer configurable
    template_dir = bundled_template_dir()
    html_template_filename = os.path.join(template_dir, 'base_template_v2.html')
    html_header_filename = os.path.join(template_dir, 'header.html')

    # Load the core template that has all the UI controls and non-task layout.
    logger.debug("Reading html annotation template %s" % html_template_filename)
    html_template = get_html(html_template_filename, config)

    # Load the header content we'll stuff in the template, which has scripts and assets we'll need
    logger.debug("Reading html header %s" % html_header_filename)
    header = get_html(html_header_filename, config)

    # Once we have the base template constructed, load the user's custom layout for their task
    html_template = html_template.replace("{{ HEADER }}", header)

    if allow_jumping_to_id:
        html_template = html_template.replace(
            '<input type="submit" value="go">', '<input type="submit" value="go" hidden>'
        )
        html_template = html_template.replace(
            '<input type="number" name="go_to" id="go_to" value="" max={{total_count}} min=0 required>',
            '<input type="number" name="go_to" id="go_to" value="" max={{total_count}} min=0 required hidden>',
        )

    if hide_navbar:
        html_template = html_template.replace(
            '<div class="navbar-nav">', '<div class="navbar-nav" hidden>'
        )

    # Assign annotation_id to each scheme if not already set.
    # The main annotation path (generate_annotation_html_template) does this for
    # config["annotation_schemes"], but phase schemas loaded from JSON files
    # (consent, prestudy, etc.) arrive here without annotation_id set.
    for idx, annotation_scheme in enumerate(annotation_schemas):
        if "annotation_id" not in annotation_scheme:
            annotation_scheme["annotation_id"] = idx

    # Pre-allocate non-conflicting keybindings across all schemas
    allocation = allocate_keybindings(annotation_schemas)
    for annotation_scheme in annotation_schemas:
        name = annotation_scheme.get("name", "")
        if name in allocation:
            annotation_scheme["_allocated_keys"] = allocation[name]

    # Handle annotation layout generation for surveyflow phases.
    # Only fall back to the global task_layout for the main annotation page
    # (phase_name is None). Phase pages should not inherit the global
    # annotation layout since it may expect annotation-only context.
    if not task_layout_file and not phase_name:
        task_layout_file = config.get("task_layout")

    if task_layout_file:
        # User provided a custom task layout file
        logger.info(f"Using custom task layout file: {task_layout_file}")

        # Resolve the path relative to the config file
        task_layout_file = resolve_project_asset_path(config, task_layout_file)

        # Read the custom task layout
        with open(task_layout_file, "rt", encoding="utf-8") as f:
            task_html_layout = "".join(f.readlines())

    else:
        # Use the dedicated annotation layout file system (auto-generated)
        try:
            layout_file_path = get_or_generate_annotation_layout(config, annotation_schemas, layout_name=phase_name)

            # Read the generated layout file
            with open(layout_file_path, "rt", encoding="utf-8") as f:
                task_html_layout = "".join(f.readlines())

        except Exception as e:
            logger.warning(f"Failed to use dedicated layout file: {e}. Falling back to inline generation.")

            # Fallback to inline generation
            # Generate inline layout
            schema_layouts = ""
            for annotation_scheme in annotation_schemas:
                schema_layout, keybindings = generate_schematic(annotation_scheme)
                schema_layouts += schema_layout + "\n"

            task_html_layout = f'<div class="annotation_schema">{schema_layouts}</div>'

    cur_html_template = html_template.replace("{{ TASK_LAYOUT }}", task_html_layout)

    # Add in a codebook link if the admin specified one
    codebook_html = ""
    if len(config.get("annotation_codebook_url", "")) > 0:
        annotation_codebook = config["annotation_codebook_url"]
        codebook_html = '<a href="{{annotation_codebook_url}}" class="nav-item nav-link">Annotation Codebook</a>'
        codebook_html = codebook_html.replace("{{annotation_codebook_url}}", annotation_codebook)

    html_template = html_template.replace("{{annotation_codebook}}", codebook_html)

    html_template = html_template.replace(
        "{{annotation_task_name}}", config["annotation_task_name"]
    )

    _ = generate_statistics_sidebar(STATS_KEYS)
    html_template = html_template.replace("{{statistics_nav}}", " ")

    #
    # Step 3, Fill in the annotation-specific pieces in the layout and save the page
    #

    logger.debug("Saw %d annotation scheme(s)" % len(annotation_schemas))

    # Keep track of all the keybindings we have
    all_keybindings = nav_keybindings(config)

    # Do not display keybindings for the first and last page
    if False:
        if i == 0:
            keybindings_desc = generate_keybindings_sidebar(config, all_keybindings[1:])
            cur_html_template = cur_html_template.replace(
                '<a class="btn btn-secondary" href="#" role="button" onclick="click_to_prev()">Move backward</a>',
                '<a class="btn btn-secondary" href="#" role="button" onclick="click_to_prev()" hidden>Move backward</a>',
            )
        elif i == len(annotation_schemas) - 1 or re.search("prestudy_fail", page):
            keybindings_desc = generate_keybindings_sidebar(config, all_keybindings[:-1])
            cur_html_template = cur_html_template.replace(
                '<a class="btn btn-secondary" href="#" role="button" onclick="click_to_next()">Move forward</a>',
                '<a class="btn btn-secondary" href="#" role="button" onclick="click_to_next()" hidden>Move forward</a>',
            )
        else:
            keybindings_desc = generate_keybindings_sidebar(config, all_keybindings)

        cur_html_template = cur_html_template.replace("{{keybindings}}", keybindings_desc)

    # Cache the html as a template for use in flask server
    site_name = generated_template_name(config, "%s.html" % phase_name, "_")

    # Usually a "generated" subdirectory of the templates directory, but not
    # when the package is installed read-only (an ordinary pip install run by a
    # non-root user, or a container). The resolver picks a writable location and
    # the Flask template loader consults the same one.
    generated_dir = resolve_generated_templates_dir(config["site_dir"])

    output_html_fname = os.path.join(generated_dir, site_name)

    # Write the file
    logger.debug("writing %s html to %s.html" % (phase_name, output_html_fname))
    with open(output_html_fname, "wt", encoding="utf-8") as outf:
        outf.write(cur_html_template)

    return site_name #output_html_fname