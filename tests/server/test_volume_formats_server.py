"""
Volume and signal formats on a live server.

Signals: a raw EDF fetched through /media/ is refused (its header holds the
patient and recording fields), a CSV beside it is served, and the
time_series display still gets its samples, which the server reads from the
same EDF itself.

Volumes: a NRRD file opens through the volume route and is refused raw; a
compressed DICOM series with no decoder installed answers 415 with the
transfer syntax and the install, not a bare 500; a DICOM SEG named where the
item's RTSTRUCT would be starts the masks, and a SEG laid on a volume that
is not its series is refused with the reason (422).

One server at a time: in-process test servers share Potato's singletons.
"""

import importlib.util
import json
import os
import shutil
from pathlib import Path

import numpy as np
import pytest
import requests
import yaml

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (create_test_config, create_test_data_file,
                                      create_test_directory)

REPO = Path(__file__).resolve().parents[2]
GENERATOR = REPO / "examples/image/ct-volume/generate_volume.py"


def _login(server, name):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": name, "pass": "p"}, timeout=10)
    s.post(f"{server.base_url}/auth", data={"email": name, "pass": "p"}, timeout=10)
    s.get(f"{server.base_url}/annotate", timeout=20)
    return s


class TestSignals:
    @pytest.fixture(scope="class")
    def server(self):
        work = Path(create_test_directory("volume_formats_signals")) / "example"
        shutil.rmtree(work, ignore_errors=True)
        shutil.copytree(REPO / "examples/advanced/time-series-intervals", work,
                        ignore=shutil.ignore_patterns("annotation_output*", "project.sqlite*",
                                                      "test_config_port_*"))
        path = work / "config.yaml"
        config = yaml.safe_load(path.read_text())
        config["data_files"] = ["data/psg.json"]           # both items name the EDF
        config["user_config"] = {"allow_all_users": True, "users": []}
        config["require_password"] = False
        path.write_text(yaml.safe_dump(config, sort_keys=False))
        srv = FlaskTestServer(port=find_free_port(preferred_port=9800,
                                                  port_range=(9800, 9849)),
                              config_file=str(path))
        if not srv.start():
            pytest.fail("server did not start")
        yield srv
        srv.stop()

    def test_the_raw_edf_is_refused_and_a_plain_file_is_served(self, server):
        s = _login(server, "sig_one")
        edf = s.get(f"{server.base_url}/media/psg-synthetic.edf", timeout=10)
        assert edf.status_code == 403
        assert b"0       " not in edf.content[:8]
        csv = s.get(f"{server.base_url}/media/accel-synthetic.csv", timeout=10)
        assert csv.status_code == 200 and csv.content

    def test_the_signal_display_still_reads_the_edf(self, server):
        s = _login(server, "sig_two")
        item = s.get(f"{server.base_url}/api/current_instance", timeout=10).json()["instance_id"]
        r = s.get(f"{server.base_url}/api/signals/window",
                  params={"instance_id": item, "field": "signal", "start": 0, "end": 30,
                          "px": 200}, timeout=20)
        assert r.status_code == 200, r.text
        channels = r.json()["channels"]
        assert channels and channels[0]["name"]


SCHEME = {"annotation_type": "volume_annotation", "name": "ct", "description": "Segment",
          "labels": [{"name": "Lesion", "value": 1}, {"name": "Bone", "value": 2}],
          "source_field": "volume", "prefill_rtstruct_field": "prefill"}


class TestVolumes:
    @pytest.fixture(scope="class")
    def server(self):
        pydicom = pytest.importorskip("pydicom")
        pytest.importorskip("nibabel")
        pytest.importorskip("highdicom")
        test_dir = create_test_directory("volume_formats_volumes")
        shutil.rmtree(os.path.join(test_dir, "media"), ignore_errors=True)
        spec = importlib.util.spec_from_file_location("generate_volume_formats", GENERATOR)
        gen = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gen)
        gen.HERE = Path(test_dir)
        gen.main()
        media = Path(test_dir) / "media"
        from potato.media import volume_masks as vm
        from potato.media import volumes as vol
        from tests.unit.test_volume_formats_dicom_compressed import recompress
        from tests.unit.test_volume_formats_readers import write_nrrd
        dicom = vol.read_volume(str(media / "phantom_dicom"))
        lesion = np.zeros(dicom.shape, bool)
        lesion[30:42, 20:31, 18:27] = True
        vm.to_dicom_seg(["Lesion"], {"Lesion": lesion}, dicom).save_as(str(media / "seg.dcm"))
        np.save(str(media / "lesion_truth.npy"), lesion)
        lps = np.diag([0.8, 1.2, 2.5, 1.0])
        write_nrrd(media / "scan.nrrd", np.arange(5 * 6 * 7, dtype=np.int16).reshape(5, 6, 7), lps)
        recompress(media / "phantom_dicom", media / "jpegll", pydicom.uid.JPEGLosslessSV1)
        data = create_test_data_file(test_dir, [
            {"id": "a", "text": "A", "volume": "phantom_dicom", "prefill": "seg.dcm"},
            {"id": "b", "text": "B", "volume": "phantom.nii.gz", "prefill": "seg.dcm"},
            {"id": "c", "text": "C", "volume": "scan.nrrd"},
            {"id": "d", "text": "D", "volume": "jpegll"}])
        config = create_test_config(test_dir, [SCHEME], data_files=[data], require_password=False,
                                    additional_config={"media_directory": "media",
                                                       "media_access": "signed_in"})
        srv = FlaskTestServer(port=find_free_port(preferred_port=9801,
                                                  port_range=(9800, 9849)),
                              config_file=config)
        if not srv.start():
            pytest.fail("server did not start")
        srv.media = media
        yield srv
        srv.stop()

    def test_a_nrrd_opens_through_the_volume_route_and_not_raw(self, server):
        s = _login(server, "vol_one")
        info = s.get(f"{server.base_url}/media/volume/scan.nrrd", params={"info": 1}, timeout=20)
        assert info.status_code == 200, info.text
        assert info.json()["shape"] == [5, 6, 7]
        assert info.json()["spacing"] == [0.8, 1.2, 2.5]
        assert s.get(f"{server.base_url}/media/scan.nrrd", timeout=10).status_code == 403

    def test_a_series_without_its_decoder_is_a_415_with_the_reason(self, server, monkeypatch):
        from pydicom.pixels import get_decoder
        from pydicom.uid import JPEGLosslessSV1
        from potato.media import volumes as vol
        vol.clear_cache()
        s = _login(server, "vol_two")
        monkeypatch.setattr(get_decoder(JPEGLosslessSV1), "_available", {})
        r = s.get(f"{server.base_url}/media/volume/jpegll", params={"info": 1}, timeout=30)
        assert r.status_code == 415, r.text
        assert "JPEG Lossless" in r.json()["error"]
        assert "potato-annotation[volumes]" in r.json()["error"]
        monkeypatch.undo()
        r = s.get(f"{server.base_url}/media/volume/jpegll", params={"info": 1}, timeout=30)
        assert r.status_code == 200, r.text

    def test_a_seg_in_the_rtstruct_field_starts_the_masks(self, server):
        from potato.media import volume_masks as vm
        s = _login(server, "vol_three")
        r = s.get(f"{server.base_url}/media/volume-tools/prefill",
                  params={"volume": "phantom_dicom", "schema": "ct", "rtstruct": "seg.dcm"},
                  timeout=60)
        assert r.status_code == 200, r.text
        body = r.json()
        assert set(body["masks"]) == {"Lesion"} and body["unmatched"] == []
        # Named in the RTSTRUCT field, but read as a SEG: the page names what
        # was read ("Started from the item's DICOM SEG"), not the field.
        assert body["source"] == "seg"
        truth = np.load(str(server.media / "lesion_truth.npy"))
        lesion = vm.label_volume({"masks": body["masks"]}, truth.shape, "Lesion")
        assert np.array_equal(lesion, truth)
        explicit = s.get(f"{server.base_url}/media/volume-tools/prefill",
                         params={"volume": "phantom_dicom", "schema": "ct", "seg": "seg.dcm"},
                         timeout=60)
        assert explicit.status_code == 200 and set(explicit.json()["masks"]) == {"Lesion"}

    def test_a_seg_on_a_volume_that_is_not_its_series_is_refused(self, server):
        s = _login(server, "vol_four")
        r = s.get(f"{server.base_url}/media/volume-tools/prefill",
                  params={"volume": "phantom.nii.gz", "schema": "ct", "seg": "seg.dcm"},
                  timeout=60)
        assert r.status_code == 422, r.text
        assert "not a DICOM series" in r.json()["error"]
