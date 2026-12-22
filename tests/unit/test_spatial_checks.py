"""Automatic checks on point-cloud sequence answers (potato/spatial_checks)."""

import math

import pytest

np = pytest.importorskip("numpy")

from potato.spatial_checks import check_sequence, points_in_box  # noqa: E402


def box(frame, track, x, y=0.0, label="Car", size=(4.0, 2.0, 1.5), yaw=0.0):
    return {"type": "cuboid_3d", "label": label, "frame": frame, "track_id": track,
            "coordinates": {"center": [x, y, 0.0], "size": list(size),
                            "rotation": [0, 0, math.sin(yaw / 2), math.cos(yaw / 2)]}}


def checks(findings):
    return [(f["check"], f["track_id"], f["frame"]) for f in findings]


def test_a_clean_track_has_no_findings():
    assert check_sequence([box(0, "a", 0), box(5, "a", 5), box(9, "a", 9)]) == []


def test_size_drift_points_at_the_odd_keyframe():
    found = check_sequence([box(0, "a", 0), box(3, "a", 3, size=(4.8, 2.0, 1.5)),
                            box(6, "a", 6)])
    assert checks(found) == [("size_drift", "a", 3)]
    assert "length varies 4.00-4.80 m (20%)" in found[0]["message"]
    # 5% is within the tolerance.
    assert check_sequence([box(0, "a", 0), box(3, "a", 3, size=(4.2, 2.0, 1.5))]) == []


def test_a_box_drawn_backwards_on_one_keyframe():
    found = check_sequence([box(0, "a", 0), box(4, "a", 4, yaw=math.pi), box(8, "a", 8)])
    assert checks(found) == [("heading_flip", "a", 4), ("heading_flip", "a", 8)]
    # A real turn of 90 degrees is not a flip.
    assert check_sequence([box(0, "a", 0), box(4, "a", 4, yaw=math.pi / 2)]) == []


def test_a_jump_is_measured_per_frame_between_keyframes():
    assert checks(check_sequence([box(0, "a", 0), box(1, "a", 6)])) == [("jump", "a", 1)]
    # 6 m over 2 frames is 3 m a frame: fine.
    assert check_sequence([box(0, "a", 0), box(2, "a", 6)]) == []


def test_a_track_split_in_two_is_flagged_on_the_second():
    # a moves 1 m a frame and ends at frame 4 (x=4); b starts at frame 6 at x=6.
    objects = [box(0, "a", 0), box(4, "a", 4), box(6, "b", 6.5), box(9, "b", 9.5)]
    found = check_sequence(objects)
    assert checks(found) == [("fragment", "b", 6)]
    assert found[0]["other_track"] == "a"
    # Another label, or far away, or long after, is a different object.
    assert check_sequence([box(0, "a", 0), box(4, "a", 4), box(6, "b", 6.5, label="Truck")]) == []
    assert check_sequence([box(0, "a", 0), box(4, "a", 4), box(6, "b", 6, y=8)]) == []
    assert check_sequence([box(0, "a", 0), box(4, "a", 4), box(12, "b", 12)]) == []


def test_points_in_an_oriented_box():
    pts = np.array([[0.0, 0.0, 0.0], [1.9, 0.0, 0.0], [0.0, 1.9, 0.0], [5.0, 5.0, 5.0]])
    b = {"center": [0, 0, 0], "size": [4, 2, 2], "rotation": [0, 0, 0, 1]}
    assert points_in_box(pts, b) == 2          # (0,1.9) is outside the 1 m half-width
    turned = dict(b, rotation=[0, 0, math.sin(math.pi / 4), math.cos(math.pi / 4)])
    assert points_in_box(pts, turned) == 2     # now (1.9, 0) is outside, (0, 1.9) inside
    assert points_in_box(np.zeros((0, 3)), b) == 0
    # Above the box but within its footprint: outside.
    assert points_in_box(np.array([[0.0, 0.0, 1.5]]), b) == 0


def test_an_empty_box_is_checked_in_each_frames_sensor_coordinates():
    # The vehicle drives 10 m a frame; the parked car is at world x=30, so at
    # sensor x=30 then 20. Frame 1's cloud has its points where they should be.
    poses = [[[1, 0, 0, 10.0 * k], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]] for k in range(2)]
    clouds = {0: np.array([[30.0, 0, 0]]), 1: np.array([[20.0, 0, 0]])}
    objects = [box(0, "a", 30), box(1, "a", 30)]
    assert check_sequence(objects, poses=poses, points_of=clouds.get) == []
    # Without the poses the frame-1 box would sit at sensor x=30: empty.
    found = check_sequence(objects, points_of=clouds.get)
    assert checks(found) == [("empty_box", "a", 1)] and found[0]["points"] == 0
    # A frame whose cloud cannot be read is skipped.
    assert check_sequence(objects, points_of=lambda f: None) == []


def test_the_viewer_gets_a_check_button_and_its_strings_in_the_page_language():
    from unittest.mock import patch
    from potato.server_utils.schemas.spatial_annotation import generate_spatial_annotation_layout
    scheme = {"annotation_type": "spatial_annotation", "name": "objs", "description": "d",
              "labels": ["Car"], "tools": ["cuboid_3d"]}
    with patch("potato.server_utils.config_module.config", {"ui_language": "de"}):
        html, _keys = generate_spatial_annotation_layout(scheme)
    assert 'data-frame-action="check-tracks"' in html and "Spuren prüfen" in html
    assert '"fragment": "Beginnt {gap} Frame(s)' in html


def test_a_closing_tag_in_a_label_cannot_end_the_script():
    from potato.server_utils.schemas.spatial_annotation import generate_spatial_annotation_layout
    scheme = {"annotation_type": "spatial_annotation", "name": "objs", "description": "d",
              "labels": ["</script><b>x"], "tools": ["cuboid_3d"]}
    html, _keys = generate_spatial_annotation_layout(scheme)
    assert "</script><b>x" not in html


# ---- review round 1 -------------------------------------------------------

def test_a_frame_without_a_pose_is_not_checked_for_points():
    poses = [[[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]]   # frame 0 only
    clouds = {0: np.array([[110.0, 0, 0]]), 1: np.array([[110.0, 0, 0]])}
    objects = [box(0, "a", 110), box(1, "a", 110)]
    assert check_sequence(objects, poses=poses, points_of=clouds.get) == []


def test_a_cloud_that_is_not_n_by_3_is_skipped_not_fatal():
    def bad(frame):
        raise ValueError("not a cloud")
    assert check_sequence([box(0, "a", 0)], points_of=bad) == []
    assert check_sequence([box(0, "a", 0)], points_of=lambda f: np.zeros((3, 2))) == []


def test_an_infinite_frame_is_left_out():
    obj = dict(box(0, "a", 0), frame=float("inf"))
    assert check_sequence([obj, box(1, "a", 1)]) == []


def test_settings_that_are_not_numbers_fall_back_to_the_defaults():
    objects = [box(0, "a", 0), box(1, "a", 6)]
    for bad in ("abc", None, float("nan")):
        assert [f["check"] for f in check_sequence(objects, settings={"max_step_m": bad})] \
            == ["jump"]
    assert check_sequence(objects, settings={"max_step_m": 10}) == []


def test_a_slow_u_turn_is_not_a_flip():
    assert check_sequence([box(0, "a", 0), box(50, "a", 0, yaw=math.radians(170))]) == []
    assert [f["check"] for f in check_sequence(
        [box(0, "a", 0), box(3, "a", 0, yaw=math.radians(170))])] == ["heading_flip"]


def test_more_boxes_than_one_check_reads_is_refused():
    from potato.spatial_checks import MAX_OBJECTS
    with pytest.raises(ValueError, match="more than"):
        check_sequence([box(k, "a", k) for k in range(MAX_OBJECTS + 1)])


def test_min_points_zero_turns_the_empty_box_check_off():
    assert check_sequence([box(0, "a", 0)], points_of=lambda f: np.zeros((0, 3)),
                          settings={"min_points": 0}) == []


def test_a_comment_opener_in_a_label_cannot_swallow_the_page():
    from potato.server_utils.schemas.spatial_annotation import generate_spatial_annotation_layout
    scheme = {"annotation_type": "spatial_annotation", "name": "objs", "description": "d",
              "labels": ["x<!--<script>y"], "tools": ["cuboid_3d"]}
    html, _keys = generate_spatial_annotation_layout(scheme)
    script = html[html.index("new PointCloudAnnotationManager"):]
    assert "<!--" not in script and "\\u003c!--" in script
