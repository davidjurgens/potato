"""infer() keeps nibabel's error text out of MonaiLabelError (CodeQL
py/stack-trace-exposure, 2.16.0): the volume route returns that message to
the annotator, and it carried the decoder's own reason."""

import logging
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("nibabel")   # infer() reads the answer with nibabel

from potato.media import monai_label

CONFIG = {"monai_label": {"servers": {"local": {"url": "http://monai.test"}}}}


def test_a_non_nifti_answer_is_refused_with_a_fixed_message(caplog):
    answer = MagicMock(status_code=200, content=b"<html>proxy error page</html>")
    session = MagicMock()
    session.post.return_value = answer
    with patch.object(monai_label, "model_labels", return_value={"tumour": 1}), \
            patch.object(monai_label, "engine_nifti", return_value=b"nifti", create=True), \
            patch("potato.media.volumes.engine_nifti", return_value=b"nifti"), \
            caplog.at_level(logging.WARNING, logger="potato.media.monai_label"), \
            pytest.raises(monai_label.MonaiLabelError) as info:
        monai_label.infer(CONFIG, "local", "seg", MagicMock(), cache_key="k-non-nifti",
                          session=session)
    assert str(info.value) == "MONAI Label's answer is not a NIfTI label map"
    assert caplog.records and caplog.records[-1].exc_info is not None   # nibabel's reason is logged
