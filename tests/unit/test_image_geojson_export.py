"""Image annotations on GeoTIFF orthomosaics exported as GeoJSON in EPSG:4326."""

import json

import pytest

PIL = pytest.importorskip("PIL")
from PIL import Image, TiffImagePlugin  # noqa: E402

from potato.export.base import ExportContext  # noqa: E402
from potato.export.registry import export_registry  # noqa: E402


def geotiff(path, epsg=4326, key=2048, size=(200, 100), origin=(8.0, 47.0), pixel=0.001):
    info = TiffImagePlugin.ImageFileDirectory_v2()
    info[33550] = (pixel, pixel, 0.0)
    info.tagtype[33550] = 12
    info[33922] = (0.0, 0.0, 0.0, origin[0], origin[1], 0.0)
    info.tagtype[33922] = 12
    info[34735] = (1, 1, 0, 2, 1024, 0, 1, 2, key, 0, 1, epsg)
    info.tagtype[34735] = 3
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size).save(path, tiffinfo=info)


def context(tmp_path, items, objects_by_item):
    scheme = {"annotation_type": "image_annotation", "name": "objs",
              "labels": ["ship"], "tools": ["bbox", "rotated_bbox", "polyline", "landmark"]}
    return ExportContext(
        config={"task_dir": str(tmp_path), "media_directory": str(tmp_path / "media")},
        schemas=[scheme], output_dir=str(tmp_path), items=items,
        annotations=[{"instance_id": iid, "user_id": "a", "image_annotations": {"objs": objs}}
                     for iid, objs in objects_by_item.items()])


def test_shapes_land_on_the_map(tmp_path):
    geotiff(tmp_path / "media" / "ortho.tif")
    objects = [
        # Pixels (10, 20) to (40, 60) on a 200 x 100 picture, 0.001 deg a pixel.
        {"type": "bbox", "label": "ship", "attributes": {"moored": True},
         "coordinates": {"x": 0.05, "y": 0.2, "width": 0.15, "height": 0.4}},
        {"type": "rotated_bbox", "label": "ship",
         "coordinates": {"cx": 0.5, "cy": 0.5, "width": 0.1, "height": 0.1, "angle": 90,
                         "aspect": 2.0}},
        {"type": "landmark", "label": "ship", "coordinates": {"x": 0.5, "y": 0.5}},
        {"type": "polyline", "label": "ship",
         "coordinates": [{"x": 0.0, "y": 0.0}, {"x": 1.0, "y": 1.0}]},
    ]
    ctx = context(tmp_path, {"o": {"id": "o", "image_url": "ortho.tif"}}, {"o": objects})
    result = export_registry.export("image_geojson", ctx, str(tmp_path / "out"))
    assert result.success and not result.warnings
    fc = json.loads((tmp_path / "out" / "image_geojson" / "o.geojson").read_text())
    box, rotated, point, line = fc["features"]
    ring = box["geometry"]["coordinates"][0]
    assert ring[0] == ring[-1] and len(ring) == 5
    lons, lats = {round(p[0], 6) for p in ring}, {round(p[1], 6) for p in ring}
    assert lons == {8.01, 8.04} and lats == {46.98, 46.94}
    # Counter-clockwise exterior ring (RFC 7946): positive shoelace area.
    assert sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:])) > 0
    assert box["properties"] == {"label": "ship", "shape": "bbox", "item_id": "o",
                                 "user_id": "a", "schema": "objs", "moored": True}
    # A 20 x 10 px box turned 90 about (100, 50) spans 10 px across, 20 down.
    rlons = {round(p[0], 6) for p in rotated["geometry"]["coordinates"][0]}
    assert rlons == {8.095, 8.105}
    assert point["geometry"] == {"type": "Point", "coordinates": [8.1, 46.95]}
    assert line["geometry"]["coordinates"] == [[8.0, 47.0], [8.2, 46.9]]


def test_a_plain_picture_and_a_missing_pyproj_are_reported(tmp_path, monkeypatch):
    (tmp_path / "media").mkdir()
    Image.new("RGB", (10, 10)).save(tmp_path / "media" / "plain.png")
    geotiff(tmp_path / "media" / "utm.tif", epsg=32632, key=3072, origin=(500000.0, 5200000.0),
            pixel=0.5)
    import builtins
    real_import = builtins.__import__

    def no_pyproj(name, *args, **kwargs):
        if name == "pyproj":
            raise ImportError("no pyproj")
        return real_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", no_pyproj)
    box = {"type": "bbox", "label": "ship",
           "coordinates": {"x": 0.1, "y": 0.1, "width": 0.1, "height": 0.1}}
    ctx = context(tmp_path, {"p": {"id": "p", "image_url": "plain.png"},
                             "u": {"id": "u", "image_url": "utm.tif"}},
                  {"p": [box], "u": [box]})
    result = export_registry.export("image_geojson", ctx, str(tmp_path / "out"))
    assert any("not a GeoTIFF" in w for w in result.warnings)
    assert any("needs pyproj" in w for w in result.warnings)
    assert result.stats["items"] == 0


def test_the_header_is_read_without_decoding_a_huge_raster(tmp_path, monkeypatch):
    from potato.training.rasters import read_georef_header
    geotiff(tmp_path / "big.tif", size=(300, 200))
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    w, h, georef = read_georef_header(str(tmp_path / "big.tif"))
    assert (w, h) == (300, 200) and georef["crs"] == "EPSG:4326"
    assert Image.MAX_IMAGE_PIXELS == 1000


BOX = {"type": "bbox", "label": "ship",
       "coordinates": {"x": 0.1, "y": 0.1, "width": 0.1, "height": 0.1}}


def test_an_epsg_code_pyproj_does_not_know_skips_only_that_item(tmp_path):
    pytest.importorskip("pyproj")
    geotiff(tmp_path / "media" / "odd.tif", epsg=32999, key=3072, origin=(500000.0, 5e6),
            pixel=0.5)
    geotiff(tmp_path / "media" / "ok.tif")
    ctx = context(tmp_path, {"x": {"id": "x", "image_url": "odd.tif"},
                             "k": {"id": "k", "image_url": "ok.tif"}}, {"x": [BOX], "k": [BOX]})
    result = export_registry.export("image_geojson", ctx, str(tmp_path / "out"))
    assert result.success and result.stats["items"] == 1
    assert any("EPSG:32999" in w for w in result.warnings)


def test_a_corner_outside_the_crs_area_is_dropped_not_written_as_infinity(tmp_path):
    pytest.importorskip("pyproj")
    # 1e6 m pixels in UTM 32N: most of the picture is off the projection.
    geotiff(tmp_path / "media" / "huge.tif", epsg=32632, key=3072, origin=(500000.0, 5e6),
            pixel=1e6)
    big = {"type": "bbox", "label": "ship",
           "coordinates": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}}
    ctx = context(tmp_path, {"h": {"id": "h", "image_url": "huge.tif"}}, {"h": [big]})
    result = export_registry.export("image_geojson", ctx, str(tmp_path / "out"))
    assert result.success
    for path in result.files_written:
        text = open(path).read()
        assert "Infinity" not in text and "NaN" not in text
        json.loads(text)
    assert any("could not be placed" in w for w in result.warnings)


def test_the_stored_media_url_form_resolves_and_an_empty_export_says_so(tmp_path):
    geotiff(tmp_path / "imgs" / "z.tif")
    ctx = context(tmp_path, {"z": {"id": "z", "image_url": "/media/z.tif"}}, {"z": [BOX]})
    ctx.config["media_directory"] = "imgs"
    result = export_registry.export("image_geojson", ctx, str(tmp_path / "out"))
    assert result.stats["items"] == 1, result.warnings
    empty = context(tmp_path, {}, {})
    result = export_registry.export("image_geojson", empty, str(tmp_path / "out2"))
    assert any("Nothing was exported" in w for w in result.warnings)


def test_pixel_is_point_shifts_a_model_transformation_by_half_a_pixel():
    from potato.training.rasters import georef_from_tags
    m = (2.0, 0.0, 0.0, 100.0, 0.0, -2.0, 0.0, 50.0) + (0.0,) * 8
    keys = (1, 1, 0, 2, 1025, 0, 1, 2, 2048, 0, 1, 4326)
    assert georef_from_tags({34264: m, 34735: keys}, "x")["transform"] == \
        [2.0, 0.0, 99.0, 0.0, -2.0, 51.0]


def test_the_header_reader_never_changes_the_pixel_limit(tmp_path, monkeypatch):
    from potato.importers._common import probe_image_size
    from potato.media import image_header
    geotiff(tmp_path / "big.tif", size=(300, 200))
    seen = []
    real = image_header.open_header

    def spy(path):
        seen.append(Image.MAX_IMAGE_PIXELS)
        return real(path)
    monkeypatch.setattr(image_header, "open_header", spy)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    assert probe_image_size(tmp_path / "big.tif") == (300, 200)
    assert seen == [1000] and Image.MAX_IMAGE_PIXELS == 1000


def test_an_empty_file_is_not_an_image(tmp_path):
    from potato.media.image_header import header_size, open_header
    (tmp_path / "empty.png").write_bytes(b"")
    assert header_size(tmp_path / "empty.png") is None
    with pytest.raises(OSError):
        with open_header(tmp_path / "empty.png"):
            pass
