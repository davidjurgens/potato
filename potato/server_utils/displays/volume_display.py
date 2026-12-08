"""
Volume display: a 3D medical volume (DICOM series, NIfTI, MGZ) shown read-only.

For tasks that ask a question about a scan rather than paint on it: scan
quality ("is there motion?"), a finding present or absent, or whether an
automated segmentation is acceptable. The same three linked views as
volume_annotation, with zoom, window presets, the voxel and millimetre
readout and sequences on one grid, and no paint tools and no answer of its
own. ``labelmap_field`` lays an item's integer label map over the scan (each
of ``labels`` drawn from its ``value``), so the annotator judges a model's
segmentation with the radio or likert question beside it.

    instance_display:
      fields:
        - key: t1
          type: volume
          label: T1-weighted scan
          display_options:
            labelmap_field: aseg
            labels:
              - {name: Left hippocampus, value: 17, color: "#dcd814"}
              - {name: Right hippocampus, value: 53, color: "#dcd814"}

The viewer is volume_annotation's (``static/volume-annotation.js``), built
by its generator in read-only mode, so the two cannot drift apart.
"""

from typing import Any, Dict

from .base import BaseDisplay

#: The scheme name a volume display's viewer uses in its requests to the
#: volume routes, which look the display field up by it.
SCHEME_PREFIX = "display:"


def display_scheme(field_config: Dict[str, Any], options: Dict[str, Any]) -> Dict[str, Any]:
    """The volume_annotation scheme the viewer is built from (read-only)."""
    key = str(field_config.get("key"))
    scheme: Dict[str, Any] = {
        "annotation_type": "volume_annotation",
        "name": SCHEME_PREFIX + key,
        # Required by the generator; read-only mode does not show it, since
        # the display's own label heads the field.
        "description": str(field_config.get("label") or key),
        "labels": options.get("labels") or [{"name": "Label", "value": 1}],
        "source_field": key,
        "_read_only": True,
    }
    for option in ("display_tags", "allow_identifying_tags", "views", "default_window",
                   "window_presets", "sequences"):
        if options.get(option) is not None:
            scheme[option] = options[option]
    if options.get("labelmap_field"):
        scheme["prefill_labelmap_field"] = options["labelmap_field"]
    return scheme


class VolumeDisplay(BaseDisplay):
    """Display type for 3D medical volumes, read-only."""

    name = "volume"
    required_fields = ["key"]
    optional_fields = {
        "labelmap_field": None,
        "labels": None,
        "display_tags": None,
        "allow_identifying_tags": None,
        "views": None,
        "default_window": None,
        "window_presets": None,
        "sequences": None,
    }
    description = "3D medical volume (DICOM, NIfTI, MGZ) in three linked views, read-only"
    supports_span_target = False

    def render(self, field_config: Dict[str, Any], data: Any) -> str:
        from ..schemas.volume_annotation import generate_volume_annotation_layout
        if not data:
            return '<div class="volume-display-empty">No volume for this item.</div>'
        options = self.get_display_options(field_config)
        html, _keys = generate_volume_annotation_layout(display_scheme(field_config, options))
        return html
