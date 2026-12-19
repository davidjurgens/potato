"""Other server-side readers of files an item names follow the item-file rules.

Inside the project only, never a server file (admin key, user database,
config, annotation output), and never a path named by an item from an
outside sender. The labeling engine and training bundles send these bytes
off the machine (to a model provider, to a GPU host); the IIIF export copies
them into its output; segment proposals show their transcript.
"""

import json
import os
from types import SimpleNamespace

import pytest

from potato.server_utils.item_files import UNTRUSTED_KEY
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory


@pytest.fixture
def project(monkeypatch):
    root = create_test_directory("item_named_file_readers")
    task = os.path.join(root, "task")
    os.makedirs(os.path.join(task, "media"))
    os.makedirs(os.path.join(task, "output"))
    with open(os.path.join(task, "admin_api_key.txt"), "w") as f:
        f.write("SECRET\n")
    with open(os.path.join(task, "media", "a.png"), "wb") as f:
        f.write(b"\x89PNG\r\n")
    with open(os.path.join(task, "manifest.json"), "w") as f:
        json.dump({"id": "m", "type": "Manifest", "items": []}, f)
    with open(os.path.join(task, "output", "secret.json"), "w") as f:
        json.dump({"token": "SECRET"}, f)
    outside = os.path.join(root, "outside.png")
    with open(outside, "wb") as f:
        f.write(b"\x89PNG\r\n")
    config = {"task_dir": task, "media_directory": "media",
              "output_annotation_dir": os.path.join(task, "output")}
    monkeypatch.setattr("potato.server_utils.config_module.config", config)
    yield config, task, outside
    cleanup_test_directory(root)


class TestLabelingEngine:
    def test_media_and_project_files_resolve(self, project):
        from potato.labeling_engine.sources.base import local_media_path
        config, task, _ = project
        assert local_media_path(config, "/media/a.png").endswith("a.png")
        assert local_media_path(config, "media/a.png").endswith("a.png")

    @pytest.mark.parametrize("ref", ["admin_api_key.txt", "/etc/hosts", "../outside.png",
                                     "output/secret.json"])
    def test_server_and_outside_files_are_refused(self, project, ref):
        from potato.labeling_engine.sources.base import SourceError, local_image_file, local_media_path
        config, _, _ = project
        with pytest.raises(SourceError):
            local_media_path(config, ref)
        assert local_image_file(config, ref) is None

    def test_an_outside_senders_item_names_no_file(self, project):
        from potato.labeling_engine.sources.base import SourceError, local_media_path
        config, _, _ = project
        item = SimpleNamespace(data={UNTRUSTED_KEY: "trace_ingestion"})
        with pytest.raises(SourceError):
            local_media_path(config, "media/a.png", item=item)
        # A /media/ reference is what annotators are shown anyway.
        assert local_media_path(config, "/media/a.png", item=item).endswith("a.png")


class TestIIIF:
    def test_manifest_reads(self, project):
        from potato.export.iiif_exporter import IIIFAnnotationExporter
        config, _, _ = project
        assert IIIFAnnotationExporter._load_manifest(config, "manifest.json", [{}])["id"] == "m"
        assert IIIFAnnotationExporter._load_manifest(config, "output/secret.json", [{}]) is None
        assert IIIFAnnotationExporter._load_manifest(
            config, "manifest.json", [{UNTRUSTED_KEY: "trace_ingestion"}]) is None


class TestTrainingBundles:
    def test_readable_media(self, project):
        from potato.server_utils.item_files import reading_item
        from potato.training.dataset import _readable_media
        _, task, outside = project
        ok = os.path.join(task, "media", "a.png")
        assert _readable_media(ok, task, "media", "media/a.png")
        assert _readable_media(outside, task, "media", outside) is None
        assert _readable_media(os.path.join(task, "admin_api_key.txt"), task) is None
        with reading_item({UNTRUSTED_KEY: "mcp:bot"}):
            assert _readable_media(ok, task, "media", "media/a.png") is None
            assert _readable_media(ok, task, "media", "/media/a.png")

    def test_link_media_refuses_server_files(self, project, tmp_path):
        from potato.training.dataset import BundleStats, _link_media
        _, task, _ = project
        stats = BundleStats()
        assert _link_media("admin_api_key.txt", task, str(tmp_path), stats) is None
        assert stats.n_media_outside == 1
        assert _link_media("media/a.png", task, str(tmp_path), stats)

    def test_render_planes_does_not_open_a_refused_file(self, project, tmp_path):
        pytest.importorskip("numpy")
        from potato.training import rasters
        _, task, outside = project
        opened = []
        import potato.science.converters.ome as ome
        orig = ome.open_ome
        ome.open_ome = lambda p, *a, **k: opened.append(p) or orig(p, *a, **k)
        problems = []
        try:
            rasters.render_planes([{"instance_id": "i1", "media_missing": outside,
                                    "targets": {"s": []}}],
                                  "train", str(tmp_path), "s", {}, task, "media",
                                  problems=problems)
        finally:
            ome.open_ome = orig
        assert opened == []
        assert any("not in the project" in p for p in problems)


class TestSegmentProposalsAndWaveform:
    def test_segment_proposals_media_path(self, project):
        from potato.ai.segment_proposals import media_path
        config, task, _ = project
        scheme = {"source_field": "audio"}
        assert media_path(config, scheme, {"audio": "media/a.png"})
        assert media_path(config, scheme, {"audio": "admin_api_key.txt"}) is None
        assert media_path(config, scheme, {"audio": "media/a.png",
                                           UNTRUSTED_KEY: "trace_ingestion"}) is None

    def test_waveform_fallback_refuses_server_files(self, project):
        from potato.server_utils.waveform_service import WaveformService
        _, task, _ = project
        svc = WaveformService.__new__(WaveformService)
        svc._task_dir = task
        resolve = next(getattr(svc, n) for n in dir(svc)
                       if n.startswith("_resolve") and callable(getattr(svc, n)))
        assert resolve("admin_api_key.txt") is None
