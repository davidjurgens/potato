"""DICOM whole-slide images go to deep zoom (openslide 4), never through the
2D transcoder, which would decode every tile at once."""

import numpy as np
import pytest

pytest.importorskip("pydicom")
openslide = pytest.importorskip("openslide")

from potato.media import images, slides  # noqa: E402
from tests.helpers.dicom_wsi import HEIGHT, WIDTH, write_dicom_wsi  # noqa: E402

pytestmark = pytest.mark.skipif(
    int(openslide.__library_version__.split(".")[0]) < 4, reason="openslide 4 reads DICOM")


def test_a_dicom_wsi_is_a_slide_with_its_size(tmp_path):
    image = write_dicom_wsi(tmp_path / "slide.dcm")
    assert slides.is_slide(str(tmp_path / "slide.dcm"))
    spec = slides.describe_slide(str(tmp_path / "slide.dcm"))
    assert (spec.width, spec.height) == (WIDTH, HEIGHT)
    region = np.asarray(slides._handle(str(tmp_path / "slide.dcm")).read_region((100, 50), 0, (1, 1)))
    assert tuple(region[0, 0, :3]) == tuple(image[50, 100])


def test_a_plain_dicom_image_is_not_a_slide(tmp_path):
    from tests.unit.test_dicom_2d_images import gradient, write_dicom
    write_dicom(tmp_path / "xray.dcm", gradient())
    assert not slides.is_slide(str(tmp_path / "xray.dcm"))


def test_the_2d_transcoder_refuses_a_slide(tmp_path):
    write_dicom_wsi(tmp_path / "slide.dcm")
    with pytest.raises(images.ImageTranscodeError, match="whole-slide image"):
        images.transcode_image(str(tmp_path / "slide.dcm"), str(tmp_path / "out.webp"))
