"""
Record Audio Layout

The annotator records a short clip for each item (a phrase read in an
assigned context, a spoken answer), listens back, and can record again. The
clip is uploaded to ``/recordings/api/upload`` and stored under the output
directory (potato/recordings.py); the scheme's answer is a small JSON object
naming the file. ``potato recordings export`` turns the clips into items for
another task, so that other people can rate them.

Config keys:
    - name, description
    - max_seconds: longest recording, after which it stops by itself (default 60)
    - min_seconds: shortest recording accepted (default 0)
    - allow_rerecord: whether a clip can be replaced (default true)
"""

import json
import logging

from .identifier_utils import (
    escape_html_content,
    generate_element_identifier,
    generate_layout_attributes,
    generate_validation_attribute,
    safe_generate_layout,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_SECONDS = 60


def generate_record_audio_layout(annotation_scheme):
    """Generate HTML for an audio recording scheme. Returns (html, keybindings)."""
    return safe_generate_layout(annotation_scheme, _generate_record_audio_layout_internal)


def _generate_record_audio_layout_internal(annotation_scheme):
    name = annotation_scheme["name"]
    description = annotation_scheme.get("description", "")
    max_seconds = annotation_scheme.get("max_seconds", DEFAULT_MAX_SECONDS)
    min_seconds = annotation_scheme.get("min_seconds", 0)
    allow_rerecord = annotation_scheme.get("allow_rerecord", True)
    if not isinstance(max_seconds, (int, float)) or isinstance(max_seconds, bool) or max_seconds <= 0:
        raise ValueError(f"record_audio scheme '{name}': max_seconds must be a positive number")

    identifiers = generate_element_identifier(name, "recording", "hidden")
    escaped = escape_html_content(name)
    settings = escape_html_content(json.dumps({
        "max_seconds": max_seconds, "min_seconds": min_seconds,
        "allow_rerecord": bool(allow_rerecord)}))
    html = f"""
    <form id="{escaped}" class="annotation-form record-audio" action="javascript:void(0)"
          data-annotation-type="record_audio" data-schema-name="{escaped}"
          data-annotation-id="{escape_html_content(str(annotation_scheme.get('annotation_id', '')))}"
          data-record-settings="{settings}" {generate_layout_attributes(annotation_scheme)}>
        <fieldset schema="{escaped}">
            <legend class="record-audio-description">{escape_html_content(description)}</legend>
            <div class="record-audio-controls">
                <button type="button" class="record-audio-btn record-audio-start">Record</button>
                <button type="button" class="record-audio-btn record-audio-stop" hidden>Stop</button>
                <span class="record-audio-timer" aria-hidden="true">0:00 / {int(max_seconds) // 60}:{int(max_seconds) % 60:02d}</span>
            </div>
            <audio class="record-audio-playback" controls preload="metadata" hidden></audio>
            <p class="record-audio-status" role="status" aria-live="polite"></p>
            <input type="hidden" class="annotation-input record-audio-input"
                   id="{identifiers['id']}" name="{identifiers['name']}"
                   schema="{identifiers['schema']}" label_name="{identifiers['label_name']}"
                   validation="{generate_validation_attribute(annotation_scheme)}" value="">
        </fieldset>
    </form>
    """
    logger.debug("Generated record_audio layout for %s", name)
    return html, []
