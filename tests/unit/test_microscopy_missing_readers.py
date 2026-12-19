"""microscopy refuses to start when it can open no image format.

Kept apart from test_microscopy.py, which skips the whole module when zarr or
tifffile is missing: CI installs neither, and this is the case these tests
cover.
"""

import importlib.util
import logging

import pytest


def _scheme(**extra):
    base = {"annotation_type": "microscopy", "name": "cells", "description": "d",
            "labels": ["damaged", {"name": "debris", "color": "#868e96"}]}
    base.update(extra)
    return base


@pytest.mark.parametrize("missing, refused", [
    (["zarr", "tifffile"], True),     # no reader at all: start refuses
    (["numpy"], True),
    (["zarr"], False),                # one reader left: a warning, not a refusal
    (["tifffile"], False),
    ([], False),
])
def test_missing_readers_refuse_start_only_when_nothing_can_open(missing, refused, monkeypatch, caplog):
    """fits_cutout refuses without astropy; microscopy used to pass validate and
    start, then fail every item with 'needs zarr' and a 415 from /api/microscopy/info."""
    from potato.science.converters import ome
    from potato.server_utils.config_module import ConfigValidationError, _validate_microscopy

    monkeypatch.setattr(ome, "missing_readers", lambda: list(missing))
    if refused:
        with pytest.raises(ConfigValidationError, match=r"potato-annotation\[microscopy\]"):
            _validate_microscopy(_scheme(), "annotation_schemes[0]")
    else:
        with caplog.at_level(logging.WARNING):
            _validate_microscopy(_scheme(), "annotation_schemes[0]")
        assert ("not installed" in caplog.text) == bool(missing)


def test_missing_readers_checks_the_real_environment(monkeypatch):
    from potato.science.converters import ome

    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a: None if name == "zarr" else real(name, *a))
    assert "zarr" in ome.missing_readers()
