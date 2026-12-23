"""
Tests for the export registry.

Verifies:
1. Exporter registration and lookup
2. Duplicate registration handling
3. Export dispatch
4. All built-in exporters are registered
"""

import os
import pytest
from unittest.mock import MagicMock
from potato.export.base import BaseExporter, ExportContext, ExportResult
from potato.export.registry import ExportRegistry, export_registry


class DummyExporter(BaseExporter):
    format_name = "dummy"
    description = "Dummy exporter for testing"
    file_extensions = [".dummy"]

    def export(self, context, output_path, options=None):
        return ExportResult(
            success=True, format_name=self.format_name,
            files_written=["test.dummy"],
        )

    def can_export(self, context):
        return True, ""


class FailExporter(BaseExporter):
    format_name = "fail"
    description = "Always fails can_export"
    file_extensions = [".fail"]

    def export(self, context, output_path, options=None):
        return ExportResult(success=False, format_name=self.format_name)

    def can_export(self, context):
        return False, "This format always fails"


class TestExportRegistry:
    def setup_method(self):
        self.registry = ExportRegistry()

    def test_register_and_get(self):
        exporter = DummyExporter()
        self.registry.register(exporter)
        assert self.registry.get("dummy") is exporter

    def test_register_duplicate_raises(self):
        self.registry.register(DummyExporter())
        with pytest.raises(ValueError, match="already registered"):
            self.registry.register(DummyExporter())

    def test_register_empty_name_raises(self):
        exporter = DummyExporter()
        exporter.format_name = ""
        with pytest.raises(ValueError, match="non-empty"):
            self.registry.register(exporter)

    def test_get_nonexistent(self):
        assert self.registry.get("nonexistent") is None

    def test_is_registered(self):
        self.registry.register(DummyExporter())
        assert self.registry.is_registered("dummy")
        assert not self.registry.is_registered("nonexistent")

    def test_get_supported_formats(self):
        self.registry.register(DummyExporter())
        self.registry.register(FailExporter())
        formats = self.registry.get_supported_formats()
        assert formats == ["dummy", "fail"]

    def test_list_exporters(self):
        self.registry.register(DummyExporter())
        exporters = self.registry.list_exporters()
        assert len(exporters) == 1
        assert exporters[0]["format_name"] == "dummy"
        assert exporters[0]["description"] == "Dummy exporter for testing"

    def test_export_unknown_format(self):
        ctx = ExportContext(
            config={}, annotations=[], items={}, schemas=[], output_dir=""
        )
        with pytest.raises(ValueError, match="Unknown export format"):
            self.registry.export("nonexistent", ctx, "/tmp")

    def test_export_can_export_false(self):
        self.registry.register(FailExporter())
        ctx = ExportContext(
            config={}, annotations=[], items={}, schemas=[], output_dir=""
        )
        result = self.registry.export("fail", ctx, "/tmp")
        assert not result.success
        assert "Cannot export" in result.errors[0]

    def test_export_success(self):
        self.registry.register(DummyExporter())
        ctx = ExportContext(
            config={}, annotations=[], items={}, schemas=[], output_dir=""
        )
        result = self.registry.export("dummy", ctx, "/tmp")
        assert result.success
        assert result.files_written == ["test.dummy"]


class TestBuiltinExportersRegistered:
    """Verify all built-in exporters are registered in the global registry."""

    def test_coco_registered(self):
        assert export_registry.is_registered("coco")

    def test_yolo_registered(self):
        assert export_registry.is_registered("yolo")

    def test_pascal_voc_registered(self):
        assert export_registry.is_registered("pascal_voc")

    def test_conll_2003_registered(self):
        assert export_registry.is_registered("conll_2003")

    def test_conll_u_registered(self):
        assert export_registry.is_registered("conll_u")

    def test_all_formats_listed(self):
        formats = export_registry.get_supported_formats()
        # Core exporters always present
        core_expected = {
            # ML-format exporters (v2.1–2.2)
            "agent_eval", "coco", "coding_eval", "conll_2003", "conll_u",
            "eaf", "mask_png", "parquet", "pascal_voc", "textgrid", "yolo",
            # CV round-trip exporters: each of these formats was import-only,
            # which is the wrong asymmetry for a migration story — a team can
            # move off the source tool but never hand work back to a colleague
            # still on it.
            "cvat", "labelme", "darwin", "kitti", "kitti_3d", "openlabel", "mot", "cityscapes",
            "davis",
            # Medical volumes: NIfTI label volumes and DICOM SEG
            "volume_nifti", "bids_dseg", "dicom_seg", "swc",
            # DICOM SR measurement report; pathology regions (QuPath, ASAP)
            "dicom_sr", "dicom_rtstruct", "qupath_geojson", "asap_xml",
            # Trajectory correction → SFT/DPO
            "trajectory_correction",
            # Tabular exporters
            "csv", "tsv", "jsonl",
            # QDA-wave exporters (v2.5.0)
            "codebook", "quotation_report",
            # REFI-QDA project exchange -- the format qualitative researchers
            # actually move projects with, between NVivo, ATLAS.ti and MAXQDA.
            # Stdlib zipfile + ElementTree, so no optional dependency.
            "qdpx",
            # ConvoKit round-trip — stdlib only, so not optional
            "convokit",
            # Keystroke / typing-dynamics streams. Falls back to JSONL when
            # pyarrow is absent, so it has no hard dependency either.
            "keystrokes",
            # Drawing-dynamics streams, the geometry counterpart. Same JSONL
            # fallback, so also no hard dependency.
            "annotation_telemetry",
            # Embodied episodes: a per-frame sidecar. Plain JSON Lines, so no
            # hard dependency either.
            "episode_jsonl",
            # The adjudicated final label -- the deliverable of an adjudicated
            # workflow, which no per-annotator format above carries.
            "adjudication",
            # Every rater's answer side by side with the final label.
            "panel_csv",
            # The labeling engine's resolved labels and certificate.
            "labeling_engine",
            # Incentive payments (price_list / bdm / belief_elicitation).
            "incentives",
            # Music tiers: JAMS, MIREX lab files, and model/annotator scores.
            "jams", "mirex_lab", "music_eval",
            # A model run scored against annotators (potato/model_validation).
            "model_validation",
            # Consensus across annotators (numpy only).
            "consensus",
            # One study's answers as the next study's pre_annotation file.
            "pre_annotation",
            # Science viewers: microscopy, chemistry, spectra, signals; ontology terms.
            "microscopy", "chemistry", "peak_table", "interval_label", "bids_events",
            "edf_annotations", "wfdb_atr",
            "ontology_terms",
            # Scheduled sessions (waves, experience sampling, Delphi).
            "schedule",
            # Audio and video timeline segments (JSONL, RTTM).
            "segments",
            # Points on video frames and point tracks (JSON, CSV).
            "video_points",
            # Oriented boxes: DOTA (images and video tracks), YOLO-OBB per video frame.
            "dota", "yolo_obb_video", "image_geojson",
            # Curated gene models (GFF3 with provenance) and their GO terms (GAF).
            "gene_model_gff3", "gaf",
            # Relations between video tracks (scene-graph JSON, CSV).
            "scene_graph",
            # Trial data from runtime phase pages (project SQLite).
            "jspsych", "runtime",
            # Interchange: W3C Web Annotation, Frictionless, Psych-DS.
            "web_annotation", "data_package", "psych_ds", "listening_test", "survey_experiments", "reliability", "lextale", "flextext", "toolbox", "igt", "ego_network", "graph", "cultural_domain", "affect_trace", "megadetector", "camtrap_dp", "darwin_core", "raven", "audacity_labels", "geojson", "geo_overlap", "iiif_annotations", "page_xml", "tei",
        }
        # HuggingFace exporter is optional (depends on datasets/huggingface_hub)
        optional = {"huggingface"}
        assert core_expected.issubset(set(formats))
        assert set(formats) - core_expected <= optional


class TestPhaseResponseExport:
    """F-047: phase/survey responses must not be silently dropped from exports."""

    def _ctx(self, include_flag, output_dir):
        return ExportContext(
            config=({"export_include_phase_data": True} if include_flag else {}),
            annotations=[{"instance_id": "i1", "user_id": "u1",
                          "labels": {"s": {"a": "a"}}, "spans": {}, "links": {}}],
            items={}, schemas=[], output_dir=output_dir,
            phase_responses=[
                {"user_id": "u1", "phase": "consent", "page": "consent",
                 "schema": "age_consent", "label_name": "I agree", "value": "I agree"},
                {"user_id": "u1", "phase": "prestudy", "page": "p",
                 "schema": "tipi_1", "label_name": "4", "value": "4"},
            ],
        )

    def test_excluded_by_default_warns_and_reports_count(self, tmp_path):
        """Default (flag off): no phase file, but a warning + excluded count, not silent."""
        out = str(tmp_path / "noflag")
        result = export_registry.export("jsonl", self._ctx(False, out), out)
        assert result.success
        # The misleading "0" is replaced by an honest excluded count + warning.
        assert result.stats.get("num_phase_responses_excluded") == 2
        assert result.stats.get("num_phase_responses") == 0
        assert any("phase/survey responses" in w for w in result.warnings)
        assert not os.path.exists(os.path.join(out, "phase_responses.jsonl"))

    def test_included_with_flag_roundtrips(self, tmp_path):
        """Flag on: phase responses written to a separate file, faithfully."""
        import json
        out = str(tmp_path / "flag")
        result = export_registry.export("jsonl", self._ctx(True, out), out)
        assert result.success
        assert result.stats.get("num_phase_responses") == 2
        assert not result.warnings
        pf = os.path.join(out, "phase_responses.jsonl")
        assert os.path.exists(pf)
        rows = [json.loads(line) for line in open(pf)]
        assert len(rows) == 2
        assert rows[0]["schema"] == "age_consent" and rows[0]["value"] == "I agree"

    def test_csv_path_also_warns(self, tmp_path):
        """The delimited (CSV) path carries the same warning/stat."""
        out = str(tmp_path / "csv")
        result = export_registry.export("csv", self._ctx(False, out), out)
        assert result.stats.get("num_phase_responses_excluded") == 2
        assert any("phase/survey responses" in w for w in result.warnings)


class TestSurveyOnlyExport:
    """potato-skill, 2.12.0 pack notes (P3): a survey-only study (phase answers,
    no item labels, no conditions or trials) got "No annotations to export"
    from csv, tsv and jsonl, although the release notes said csv/tsv wrote it."""

    def _ctx(self, include_flag, output_dir):
        return ExportContext(
            config=({"export_include_phase_data": True} if include_flag else {}),
            annotations=[], items={}, schemas=[], output_dir=output_dir,
            phase_responses=[
                {"user_id": "u1", "phase": "prestudy", "page": "p",
                 "schema": "tipi_1", "label_name": "4", "value": "4"}],
        )

    @pytest.mark.parametrize("fmt", ["csv", "tsv", "jsonl"])
    def test_phase_answers_export_with_the_flag(self, tmp_path, fmt):
        out = str(tmp_path / fmt)
        result = export_registry.export(fmt, self._ctx(True, out), out)
        assert result.success, result.errors
        assert os.path.exists(os.path.join(out, f"phase_responses.{fmt}"))
        assert not os.path.exists(os.path.join(out, f"annotations.{fmt}"))

    @pytest.mark.parametrize("fmt", ["csv", "tsv", "jsonl"])
    def test_without_the_flag_the_refusal_names_it(self, tmp_path, fmt):
        out = str(tmp_path / f"{fmt}_noflag")
        ok, reason = export_registry.get(fmt).can_export(self._ctx(False, out))
        assert not ok and "export_include_phase_data" in reason


class TestTheFormatListIsPinned:
    """Adding or removing an export format is a documented, deliberate change.

    `qdpx` arrived and the count went 29 -> 30 with nothing on either side
    noticing: the skill pack's guard table did not cover this registry, so the
    number it published was simply wrong until somebody counted by hand.

    Pinning the names rather than the count means a failure says *which* format
    moved, which is the thing you need in order to update the docs and the
    agent-facing tables.
    """

    EXPECTED = {
        # tabular
        "csv", "tsv", "jsonl", "parquet", "huggingface",
        # text / linguistic
        "conll_2003", "conll_u", "convokit", "eaf", "textgrid",
        "codebook", "quotation_report", "qdpx",
        # vision and tracking
        "coco", "yolo", "pascal_voc", "mask_png", "cvat", "labelme",
        "darwin", "cityscapes", "kitti", "kitti_3d", "openlabel", "mot", "dota",
        "yolo_obb_video", "image_geojson", "davis",
        # genomics
        "gene_model_gff3", "gaf",
        # medical volumes
        "volume_nifti", "bids_dseg", "dicom_seg", "swc",
        "dicom_sr", "dicom_rtstruct", "qupath_geojson", "asap_xml",
        # agent evaluation and behaviour
        "agent_eval", "coding_eval", "episode_jsonl",
        "trajectory_correction", "annotation_telemetry", "keystrokes",
        # behavioral experiments
        "jspsych", "runtime",
        # interchange and repository packaging
        "web_annotation", "data_package", "psych_ds", "listening_test", "survey_experiments", "reliability", "lextale", "flextext", "toolbox", "igt", "ego_network", "graph", "cultural_domain", "affect_trace", "megadetector", "camtrap_dp", "darwin_core", "raven", "audacity_labels", "geojson", "geo_overlap", "iiif_annotations", "page_xml", "tei",
        # consensus across annotators (Zooniverse-style aggregation)
        "consensus",
        # stage-1 answers as a stage-2 pre_annotation predictions_file
        "pre_annotation",
        # science viewers and ontology terms
        "microscopy", "chemistry", "peak_table", "interval_label", "bids_events",
            "edf_annotations", "wfdb_atr",
        "ontology_terms",
        # scheduled sessions
        "schedule",
        # audio and video timeline segments
        "segments",
        # points on video frames and point tracks
        "video_points",
        # relations between video tracks
        "scene_graph",
        # adjudication outcome
        "adjudication",
        # one row per item, raters side by side
        "panel_csv",
        # labeling engine deliverable
        "labeling_engine",
        # incentive payments
        "incentives",
        # music tiers (music_role): JAMS, lab files, mir_eval scores
        "jams", "mirex_lab", "music_eval",
        # model run vs annotators, with their agreement as the ceiling
        "model_validation",
    }

    def test_every_registered_format_is_accounted_for(self):
        from potato.export.registry import export_registry

        registered = set(export_registry.get_supported_formats())
        added = registered - self.EXPECTED
        removed = self.EXPECTED - registered

        assert not added, (
            f"new export format(s) {sorted(added)}: add them to EXPECTED here, "
            f"to the format matrix in the docs, and to the agent-facing tables"
        )
        assert not removed, (
            f"export format(s) {sorted(removed)} disappeared from the registry"
        )
