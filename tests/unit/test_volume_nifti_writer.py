"""The 3D view builds its label overlay as a NIfTI in the browser
(volume-annotation.js niftiBytes). Written by the real function under Node
and read back with nibabel: same voxels, same affine."""

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

nib = pytest.importorskip("nibabel")
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

SOURCE = Path(__file__).resolve().parents[2] / "potato/static/volume-annotation.js"


def test_the_browser_nifti_reads_back_with_nibabel(tmp_path):
    affine = [[-0.8, 0, 0, 38.4], [0, -0.8, 0, 32.0], [0, 0, 2.5, -60.0]]
    script = f"""
        global.window = global;
        require({json.dumps(str(SOURCE))});
        const dims = [4, 3, 2];
        const data = new Uint16Array(24);
        data[0] = 3; data[5] = 1035; data[23] = 7;
        const bytes = window.VolumeAnnotationNifti.niftiBytes(data, dims, [0.8, 0.8, 2.5],
                                                               {json.dumps(affine)});
        require('fs').writeFileSync({json.dumps(str(tmp_path / "labels.nii"))}, Buffer.from(bytes));
    """
    subprocess.run(["node", "-e", script], check=True, timeout=30)
    image = nib.load(str(tmp_path / "labels.nii"))
    data = np.asanyarray(image.dataobj)
    assert data.shape == (4, 3, 2) and data.dtype == np.uint16
    # i fastest: flat index n is (n % 4, n // 4 % 3, n // 12).
    assert data[0, 0, 0] == 3 and data[1, 1, 0] == 1035 and data[3, 2, 1] == 7
    assert int(data.astype(int).sum()) == 3 + 1035 + 7
    assert np.allclose(image.affine[:3], affine)
    assert np.allclose(image.header.get_zooms(), (0.8, 0.8, 2.5))
