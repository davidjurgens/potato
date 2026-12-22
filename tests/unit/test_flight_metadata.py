"""Drone flight metadata: DJI SRT sidecars, photo EXIF/XMP, the camera's
ground footprint, and `potato flight` on a data file."""

import io
import json
import math

import pytest

from potato.media.flight import (EARTH_RADIUS_M, footprint, item_metadata, main,
                                 parse_dji_srt, read_photo)

NEW_SRT = """1
00:00:00,000 --> 00:00:00,033
<font size="28">FrameCnt: 1, DiffTime: 33ms
2024-05-01 12:00:00.123
[iso: 100] [shutter: 1/1000.0] [fnum: 2.8] [ev: 0] [focal_len: 24.00] [latitude: 47.123456] [longitude: 8.654321] [rel_alt: 50.000 abs_alt: 512.300] [gb_yaw: 10.0 gb_pitch: -90.0 gb_roll: 0.0] </font>

2
00:00:01,000 --> 00:00:01,033
<font size="28">FrameCnt: 31, DiffTime: 33ms
[latitude: 47.123556] [longitude: 8.654321] [rel_alt: 60.000 abs_alt: 522.300] [gb_yaw: 10.0 gb_pitch: -90.0 gb_roll: 0.0] </font>
"""

OLD_SRT = """1
00:00:00,000 --> 00:00:01,000
F/2.8, SS 500, ISO 100, EV 0, DZOOM 1.0, GPS (8.6543, 47.1234, 19), D 21.4m, H 30.5m, H.S 0.0m/s, V.S 0.0m/s
"""


def metres(ring, lat, lon):
    """[(east, north)] metres of a footprint ring's corners from (lat, lon)."""
    out = []
    for plon, plat in ring[:4]:
        north = math.radians(plat - lat) * EARTH_RADIUS_M
        east = math.radians(plon - lon) * EARTH_RADIUS_M * math.cos(math.radians(lat))
        out.append((east, north))
    return out


class TestSRT:
    def test_the_bracketed_layout(self):
        first, second = parse_dji_srt(NEW_SRT)
        assert first == {"time": 0.0, "focal_35mm": 24.0, "lat": 47.123456, "lon": 8.654321,
                         "rel_alt": 50.0, "abs_alt": 512.3, "yaw": 10.0, "pitch": -90.0,
                         "roll": 0.0}
        assert second["time"] == 1.0 and second["rel_alt"] == 60.0

    def test_the_older_layout(self):
        (rec,) = parse_dji_srt(OLD_SRT)
        assert (rec["lon"], rec["lat"], rec["rel_alt"]) == (8.6543, 47.1234, 30.5)

    def test_a_focal_length_in_tenths_of_a_millimetre(self):
        # Air 2S / Mini 3 style: [focal_len : 240] is 24 mm.
        (rec,) = parse_dji_srt("1\n00:00:00,000 --> 00:00:01,000\n[focal_len : 240] "
                               "[latitude: 47.1] [longitude: 8.6] [rel_alt: 100.0]\n")
        assert rec["focal_35mm"] == 24.0
        # Millimetres with decimals stay millimetres, telephoto included.
        (tele,) = parse_dji_srt("1\n00:00:00,000 --> 00:00:01,000\n[focal_len: 162.00] "
                                "[latitude: 47.1] [longitude: 8.6]\n")
        assert tele["focal_35mm"] == 162.0

    def test_exif_focal_length_is_whole_millimetres(self, tmp_path):
        pytest.importorskip("PIL")
        from PIL import Image
        exif = Image.Exif()
        exif.get_ifd(0x8825).update({1: "N", 2: (47.0, 0.0, 0.0), 3: "E", 4: (8.0, 0.0, 0.0)})
        exif.get_ifd(0x8769)[0xA405] = 162
        Image.new("RGB", (4, 4)).save(tmp_path / "t.jpg", "JPEG", exif=exif)
        assert read_photo(str(tmp_path / "t.jpg"))["focal_35mm"] == 162.0

    def test_the_older_layout_with_a_barometer_height(self):
        (rec,) = parse_dji_srt("1\n00:00:00,000 --> 00:00:01,000\nHOME(8.65,47.12) "
                               "2017.08.13 GPS(8.6543,47.1234,19) BAROMETER:30.5\n")
        assert rec["rel_alt"] == 30.5

    def test_a_position_off_the_globe_is_dropped(self):
        assert parse_dji_srt("1\n00:00:00,000 --> 00:00:01,000\n[latitude: 95.0] "
                             "[longitude: 500.0]\n") == []

    def test_windows_line_ends_a_bom_and_a_zero_fix(self):
        text = "﻿" + NEW_SRT.replace("\n", "\r\n")
        assert len(parse_dji_srt(text)) == 2
        assert parse_dji_srt("1\n00:00:00,000 --> 00:00:01,000\n[latitude: 0.0] "
                             "[longitude: 0.0]\n") == []


class TestPhoto:
    def test_exif_gps_and_dji_xmp(self, tmp_path):
        PIL = pytest.importorskip("PIL")
        from PIL import Image
        exif = Image.Exif()
        gps = exif.get_ifd(0x8825)
        gps.update({1: "S", 2: (33.0, 51.0, 36.0), 3: "E", 4: (151.0, 12.0, 0.0), 5: 0, 6: 40.0})
        exif.get_ifd(0x8769)[0xA405] = 24
        xmp = (b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF><rdf:Description '
               b'drone-dji:RelativeAltitude="+80.20" drone-dji:GimbalPitchDegree="-45.0" '
               b'drone-dji:GimbalYawDegree="+30.0"/></rdf:RDF></x:xmpmeta>')
        path = tmp_path / "DJI_0001.JPG"
        Image.new("RGB", (40, 30)).save(path, "JPEG", exif=exif, xmp=xmp)
        rec = read_photo(str(path))
        assert rec["lat"] == pytest.approx(-33.86) and rec["lon"] == pytest.approx(151.2)
        assert (rec["rel_alt"], rec["pitch"], rec["yaw"], rec["focal_35mm"]) == (80.2, -45.0,
                                                                                 30.0, 24.0)

    def test_a_photo_without_its_hemisphere_refs_has_no_position(self, tmp_path):
        # Guessing N and E would mirror a southern or western photo.
        pytest.importorskip("PIL")
        from PIL import Image
        exif = Image.Exif()
        exif.get_ifd(0x8825).update({2: (33.0, 51.0, 36.0), 4: (151.0, 12.0, 0.0)})
        Image.new("RGB", (4, 4)).save(tmp_path / "a.jpg", "JPEG", exif=exif)
        assert read_photo(str(tmp_path / "a.jpg")) is None

    def test_a_photo_without_gps_has_no_record(self, tmp_path):
        pytest.importorskip("PIL")
        from PIL import Image
        Image.new("RGB", (4, 4)).save(tmp_path / "a.jpg")
        assert read_photo(str(tmp_path / "a.jpg")) is None


# The 35 mm equivalent is defined on the frame's diagonal: half of 43.27 mm
# over 24 mm is 0.9014; a 4:3 picture splits it 0.8 across (0.7211) and 0.6
# down (0.5408), so at 100 m straight down it is 144.2 m by 108.2 m.
HALF_W, HALF_H = 72.111, 54.083


class TestFootprint:
    def test_straight_down_with_north_up(self):
        ring = footprint({"lat": 47.0, "lon": 8.0, "rel_alt": 100.0, "focal_35mm": 24.0,
                          "pitch": -90.0, "yaw": 0.0})
        (tl, tr, br, bl) = metres(ring, 47.0, 8.0)
        assert tl == pytest.approx((-HALF_W, HALF_H), abs=0.01)
        assert br == pytest.approx((HALF_W, -HALF_H), abs=0.01)
        assert ring[0] == ring[4]

    @pytest.mark.parametrize("aspect", [4 / 3, 3 / 2, 16 / 9])
    def test_the_diagonal_field_of_view_is_kept_at_every_aspect(self, aspect):
        ring = footprint({"lat": 0.0, "lon": 0.0, "rel_alt": 100.0, "focal_35mm": 24.0},
                         aspect=aspect)
        tl = metres(ring, 0.0, 0.0)[0]
        assert math.hypot(*tl) == pytest.approx(100 * math.hypot(36, 24) / 2 / 24, rel=1e-4)
        assert -tl[0] / tl[1] == pytest.approx(aspect, rel=1e-4)

    def test_across_the_antimeridian_and_at_a_pole(self):
        ring = footprint({"lat": 0.0, "lon": 179.9999, "rel_alt": 100.0})
        assert all(-180 <= lon < 180 for lon, _lat in ring)
        assert any(lon < 0 for lon, _lat in ring)          # the east side wrapped
        assert footprint({"lat": 90.0, "lon": 0.0, "rel_alt": 100.0}) is None

    def test_the_heading_turns_the_footprint(self):
        ring = footprint({"lat": 0.0, "lon": 0.0, "rel_alt": 100.0, "focal_35mm": 24.0,
                          "pitch": -90.0, "yaw": 90.0})
        # Facing east, the top of the picture is east: top-left is north-east.
        tl = metres(ring, 0.0, 0.0)[0]
        assert tl == pytest.approx((HALF_H, HALF_W), abs=0.01)

    def test_an_oblique_view_reaches_forward(self):
        # Pitch -45 with a 28.4-degree half-height (atan(0.5408)): the top
        # edge looks 16.6 degrees down and meets the ground 336 m ahead; the
        # bottom edge 73.4 degrees down, 30 m.
        half = math.degrees(math.atan(HALF_H / 100))
        ring = footprint({"lat": 0.0, "lon": 0.0, "rel_alt": 100.0, "focal_35mm": 24.0,
                          "pitch": -45.0, "yaw": 0.0})
        (tl, tr, br, bl) = metres(ring, 0.0, 0.0)
        assert tl[1] == pytest.approx(100 / math.tan(math.radians(45 - half)), rel=1e-3)
        assert bl[1] == pytest.approx(100 / math.tan(math.radians(45 + half)), rel=1e-3)

    def test_a_view_above_the_horizon_is_cut_at_ten_altitudes(self):
        # Pitch -10: the top edge looks 18.4 degrees up and never meets the
        # ground, so it stops 10 x 100 m away.
        ring = footprint({"lat": 0.0, "lon": 0.0, "rel_alt": 100.0, "focal_35mm": 24.0,
                          "pitch": -10.0, "yaw": 0.0})
        tl = metres(ring, 0.0, 0.0)[0]
        assert math.hypot(*tl) == pytest.approx(1000.0, rel=1e-6)
        assert footprint({"lat": 0.0, "lon": 0.0}) is None


def test_item_metadata_for_a_video():
    meta = item_metadata(parse_dji_srt(NEW_SRT), aspect=16 / 9)
    assert meta["altitude"] == 55.0        # the median of 50 and 60
    assert meta["flight"]["rel_alt_min"] == 50.0 and meta["flight"]["rel_alt_max"] == 60.0
    kinds = [f["properties"]["kind"] for f in meta["flight_footprint"]["features"]]
    assert kinds == ["flight_path", "camera_footprint", "camera_footprint"]


def test_the_cli_adds_metadata_to_the_items(tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    (media / "DJI_0001.MP4").write_bytes(b"")
    (media / "DJI_0001.SRT").write_text(NEW_SRT)
    data = tmp_path / "items.jsonl"
    data.write_text(json.dumps({"id": "v1", "video_url": "DJI_0001.MP4"}) + "\n"
                    + json.dumps({"id": "v2", "video_url": "https://x/y.mp4"}) + "\n"
                    + json.dumps({"id": "v3", "video_url": "../outside.mp4"}) + "\n")
    out = tmp_path / "out.jsonl"
    assert main([str(data), "--media-dir", str(media), "-o", str(out)]) == 0
    v1, v2, v3 = (json.loads(l) for l in out.read_text().splitlines())
    assert v1["flight"]["lat"] == 47.123456 and "flight_footprint" in v1
    assert "flight" not in v2 and "flight" not in v3


def test_a_symlinked_sidecar_cannot_reach_outside_the_media_folder(tmp_path):
    media, elsewhere = tmp_path / "media", tmp_path / "elsewhere"
    media.mkdir()
    elsewhere.mkdir()
    (elsewhere / "secret.SRT").write_text(NEW_SRT)
    (media / "sl.mp4").write_bytes(b"")
    (media / "sl.SRT").symlink_to(elsewhere / "secret.SRT")
    items, warnings = [{"video_url": "sl.mp4"}], []
    from potato.media.flight import annotate_items
    assert annotate_items(items, str(media), "video_url", warnings) == 0
    assert "flight" not in items[0]


def test_a_bad_path_is_skipped_not_fatal(tmp_path):
    from potato.media.flight import annotate_items
    (tmp_path / "DJI_0001.MP4").write_bytes(b"")
    (tmp_path / "DJI_0001.SRT").write_text(NEW_SRT)
    items = [{"video_url": "a\x00b.mp4"}, {"video_url": "DJI_0001.MP4"},
             {"video_url": "DJI%5F0001.MP4"}]
    warnings = []
    assert annotate_items(items, str(tmp_path), "video_url", warnings) == 2
    assert any("not a usable file name" in w for w in warnings)


def test_the_cli_keeps_a_single_object_and_refuses_to_overwrite_its_input(tmp_path):
    (tmp_path / "DJI_0001.MP4").write_bytes(b"")
    (tmp_path / "DJI_0001.SRT").write_text(NEW_SRT)
    data = tmp_path / "item.json"
    data.write_text(json.dumps({"id": "v1", "video_url": "DJI_0001.MP4"}))
    assert main([str(data), "--media-dir", str(tmp_path), "-o", str(data)]) == 2
    assert main([str(data), "--media-dir", str(tmp_path / "nope"), "-o",
                 str(tmp_path / "o.json")]) == 2
    assert main([str(data), "--media-dir", str(tmp_path), "-o",
                 str(tmp_path / "no" / "dir" / "o.json")]) == 2
    assert main([str(data), "--media-dir", str(tmp_path), "-o", str(tmp_path / "o.json")]) == 0
    out = json.loads((tmp_path / "o.json").read_text())
    assert isinstance(out, dict) and out["flight"]["lat"] == 47.123456
