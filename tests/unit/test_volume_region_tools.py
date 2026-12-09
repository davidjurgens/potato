"""4D frames, oblique planes, the region tools (threshold, grow-cut), and the
read-only overlays (surfaces, tracts, registration transforms) of
volume_annotation. Decided 2026-12-08 (medical imaging, remaining items).
"""

import struct

import numpy as np
import pytest

nib = pytest.importorskip("nibabel")

from potato.media import volume_overlays as ov  # noqa: E402
from potato.media.volume_masks import grid_problem  # noqa: E402
from potato.media.volume_tools import ToolError, grow_cut, otsu_threshold, threshold_region  # noqa: E402
from potato.media.volumes import (VolumeError, describe, frame_of, oblique_basis,  # noqa: E402
                                  oblique_geometry, oblique_slice, oblique_voxels, read_volume,
                                  view_slice)


def _save(tmp_path, name, data, affine=None):
    path = tmp_path / name
    nib.save(nib.Nifti1Image(np.asarray(data), np.eye(4) if affine is None else affine), str(path))
    return str(path)


# -- 4D -------------------------------------------------------------------------

def test_a_4d_volume_opens_at_frame_0_and_gives_every_frame(tmp_path):
    data = np.stack([np.full((4, 5, 6), t, np.float32) for t in range(3)], axis=-1)
    volume = read_volume(_save(tmp_path, "cine.nii.gz", data))
    assert volume.shape == (4, 5, 6) and volume.frame_count == 3
    assert describe(volume)["frames"] == 3
    assert float(volume.data.max()) == 0
    assert float(frame_of(volume, 2).data.min()) == 2
    assert frame_of(volume, 2) is frame_of(volume, 2)          # kept, not rebuilt
    with pytest.raises(VolumeError, match="outside 0..2"):
        frame_of(volume, 3)


def test_a_3d_volume_has_one_frame(tmp_path):
    volume = read_volume(_save(tmp_path, "ct.nii.gz", np.zeros((4, 5, 6), np.int16)))
    assert volume.frame_count == 1 and describe(volume)["frames"] == 1
    assert frame_of(volume, 0) is volume


def test_a_4d_label_map_is_refused_as_a_prefill(tmp_path):
    image = read_volume(_save(tmp_path, "t1.nii.gz", np.zeros((4, 5, 6), np.int16)))
    labels = read_volume(_save(tmp_path, "lab.nii.gz", np.zeros((4, 5, 6, 2), np.int16)))
    assert "2 frames" in grid_problem(labels, image)


# -- oblique planes -------------------------------------------------------------

#: Shared with tests/jest/volume-oblique.test.js: the browser's mapping from a
#: cell to a voxel must give these same numbers.
OBLIQUE_CASES = [
    # (shape, spacing, center, tilt_i, tilt_j, offset mm, (c, r), voxel)
    ((10, 8, 6), (1.0, 1.0, 1.0), (5, 4, 3), 0, 0, 0.0, (7, 7), (5.0, 4.0, 3.0)),
    ((10, 8, 6), (1.0, 1.0, 1.0), (5, 4, 3), 0, 0, 2.0, (8, 6), (4.0, 5.0, 5.0)),
    ((10, 8, 6), (1.0, 1.0, 1.0), (5, 4, 3), 90, 0, 0.0, (8, 6), (4.0, 4.0, 4.0)),
    ((10, 8, 6), (2.0, 1.0, 0.5), (5, 4, 3), 30, 45, 1.0, (40, 30),
     (1.2845, -0.1806, 14.301)),
]


@pytest.mark.parametrize("shape, spacing, center, ti, tj, offset, cell, expected", OBLIQUE_CASES)
def test_oblique_cells_map_to_these_voxels(shape, spacing, center, ti, tj, offset, cell, expected):
    volume = read_volume_stub(shape, spacing)
    voxels = oblique_voxels(volume, center, ti, tj, offset)
    c, r = cell
    assert np.allclose(voxels[r, c], expected, atol=1e-3)


def read_volume_stub(shape, spacing):
    class Stub:
        pass
    stub = Stub()
    stub.shape, stub.spacing = shape, spacing
    return stub


def test_oblique_geometry_covers_the_diagonal():
    assert oblique_geometry(read_volume_stub((10, 8, 6), (1.0, 1.0, 1.0))) == (15, 1.0)
    cells, step = oblique_geometry(read_volume_stub((512, 512, 400), (0.5, 0.5, 1.0)))
    assert step == 0.5 and cells == 768                        # capped


def test_the_basis_at_zero_tilt_is_the_axial_view():
    a, b, n = oblique_basis(0, 0)
    assert np.allclose(a, [-1, 0, 0]) and np.allclose(b, [0, -1, 0]) and np.allclose(n, [0, 0, 1])


def test_an_untilted_oblique_plane_shows_the_axial_slice(tmp_path):
    data = np.random.default_rng(1).normal(size=(9, 7, 5)).astype(np.float32)
    volume = read_volume(_save(tmp_path, "v.nii.gz", data))
    center = (4, 3, 2)
    plane = oblique_slice(volume, center, 0, 0, 0)
    axial = view_slice(volume, "axial", 2)                     # rows j desc, cols i desc
    size = plane.shape[0]
    h = (size - 1) // 2
    # Cell (h, h) is the centre voxel; one column right is i - 1, one row down j - 1.
    assert plane[h, h] == pytest.approx(volume.data[4, 3, 2], abs=1e-5)
    assert plane[h, h + 1] == pytest.approx(volume.data[3, 3, 2], abs=1e-5)
    assert plane[h + 1, h] == pytest.approx(volume.data[4, 2, 2], abs=1e-5)
    assert axial[7 - 1 - 3, 9 - 1 - 4] == pytest.approx(volume.data[4, 3, 2])
    assert np.isnan(plane[0, 0])                               # outside the volume


# -- threshold and grow-cut -------------------------------------------------------

def _sphere(n=48, radius=10, value=100.0, noise=4.0):
    grid = np.indices((n, n, n)).astype(float)
    distance = np.sqrt(((grid - n / 2) ** 2).sum(0))
    data = np.where(distance < radius, value, 0.0)
    return data + np.random.default_rng(0).normal(0, noise, data.shape), distance < radius


def test_otsu_splits_two_classes():
    values = np.r_[np.full(100, 10.0), np.full(100, 90.0)]
    assert 10 < otsu_threshold(values) < 90
    with pytest.raises(ToolError, match="the same"):
        otsu_threshold(np.full(10, 3.0))


def test_threshold_keeps_the_region_at_the_box_centre():
    data, truth = _sphere()
    plane = data[:, :, 24]
    mask, low, high = threshold_region(plane, (10, 10, 38, 38))
    assert high is None and 0 < low < 100
    assert (mask == truth[:, :, 24]).mean() > 0.99
    # Only the connected region: a second bright blob in the box is left out.
    plane = plane.copy()
    plane[11:14, 11:14] = 100
    mask, _t, _k = threshold_region(plane, (10, 10, 38, 38))
    assert not mask[12, 12]


def test_threshold_splits_three_tissues_down_to_the_centres():
    # Found 2026-12-08: a box around the CT phantom's lesion also held part
    # of the bone ring. One split put bone against the rest, and the lesion
    # came back with the soft tissue around it.
    rng = np.random.default_rng(3)
    plane = 40 + rng.normal(0, 6, (60, 60))                    # soft tissue
    grid = np.indices(plane.shape)
    lesion = np.hypot(grid[0] - 25, grid[1] - 25) < 10
    plane[lesion] = 120 + rng.normal(0, 6, int(lesion.sum()))
    plane[45:52, 15:40] = 700                                  # bone, in the box
    mask, low, high = threshold_region(plane, (5, 5, 46, 54))
    assert 40 < low < 120 and 120 < high < 700
    assert (mask == lesion).mean() > 0.99
    # Air, soft tissue and the lesion: air goes first, then soft tissue.
    plane[45:52, 15:40] = -1000
    mask, low, _high = threshold_region(plane, (5, 5, 46, 54))
    assert 40 < low < 120 and (mask == lesion).mean() > 0.99


def test_one_tissue_is_not_split_twice():
    rng = np.random.default_rng(4)
    plane = 40 + rng.normal(0, 6, (40, 40))
    plane[10:30, 10:30] = 120 + rng.normal(0, 6, (20, 20))
    mask, low, high = threshold_region(plane, (2, 2, 38, 38))
    assert high is None and mask[10:30, 10:30].mean() > 0.98


def test_a_tiny_threshold_box_is_refused():
    with pytest.raises(ToolError, match="two voxels"):
        threshold_region(np.zeros((10, 10)), (2, 2, 3, 3))


def test_grow_cut_fills_the_structure_from_a_stroke():
    data, truth = _sphere()
    seeds = np.zeros(truth.shape, bool)
    seeds[23:26, 23:26, 23:26] = True
    mask, info = grow_cut(data, seeds, margin=16)
    dice = 2 * (mask & truth).sum() / (mask.sum() + truth.sum())
    assert dice > 0.97 and info["converged"]


def test_grow_cut_does_not_take_another_labels_voxels():
    data, truth = _sphere()
    seeds = np.zeros(truth.shape, bool)
    seeds[23:26, 23:26, 23:26] = True
    blocked = np.zeros(truth.shape, bool)
    blocked[:, :, 28:] = truth[:, :, 28:]                      # the top of the sphere is another label's
    mask, _info = grow_cut(data, seeds, blocked, margin=16)
    # The other label's voxels are background seeds: never taken, and they
    # compete for the sphere's uniform middle, so it still grows, but less.
    assert not (mask & blocked).any()
    assert mask.sum() > 20 * seeds.sum()


def test_grow_cut_refuses_no_strokes_and_a_huge_region():
    data = np.zeros((20, 20, 20))
    with pytest.raises(ToolError, match="paint the label"):
        grow_cut(data, np.zeros(data.shape, bool))
    seeds = np.zeros(data.shape, bool)
    seeds[0, 0, 0] = seeds[-1, -1, -1] = True
    # Patch the limit grow_cut reads: its own module's globals. Another test
    # in the same worker may have reloaded the module, and then
    # `potato.media.volume_tools` is a different module object.
    original = grow_cut.__globals__["GROW_MAX_VOXELS"]
    grow_cut.__globals__["GROW_MAX_VOXELS"] = 1000
    try:
        with pytest.raises(ToolError, match="one structure at a time"):
            grow_cut(data, seeds)
    finally:
        grow_cut.__globals__["GROW_MAX_VOXELS"] = original


# -- overlays ---------------------------------------------------------------------

AFFINE = np.array([[2.0, 0, 0, -10], [0, 2.0, 0, -20], [0, 0, 3.0, 5], [0, 0, 0, 1]])


def _volume(tmp_path):
    return read_volume(_save(tmp_path, "t1.nii.gz", np.zeros((10, 10, 10), np.int16), AFFINE))


def _decode_surface(payload):
    nv, nt = struct.unpack("<II", payload[:8])
    verts = np.frombuffer(payload, "<f4", nv * 3, 8).reshape(-1, 3)
    tris = np.frombuffer(payload, "<u4", nt * 3, 8 + nv * 12).reshape(-1, 3)
    return verts, tris


def test_a_gifti_surface_arrives_in_voxels(tmp_path):
    mm = np.array([[-10.0, -20, 5], [-8, -20, 5], [-10, -16, 11]], np.float32)
    tris = np.array([[0, 1, 2]], np.int32)
    gii = nib.gifti.GiftiImage(darrays=[
        nib.gifti.GiftiDataArray(mm, intent="NIFTI_INTENT_POINTSET"),
        nib.gifti.GiftiDataArray(tris, intent="NIFTI_INTENT_TRIANGLE")])
    path = tmp_path / "lh.pial.surf.gii"
    nib.save(gii, str(path))
    kind, payload, info = ov.overlay_payload(str(path), _volume(tmp_path))
    verts, got = _decode_surface(payload)
    assert kind == "surface" and info == {"vertices": 3, "triangles": 1}
    assert np.allclose(verts, [[0, 0, 0], [1, 0, 0], [0, 2, 2]])
    assert got.tolist() == [[0, 1, 2]]


def test_a_freesurfer_surface_is_moved_by_its_cras(tmp_path):
    from nibabel.freesurfer import write_geometry
    path = tmp_path / "lh.white"
    coords = np.array([[0.0, 0, 0], [2, 0, 0], [0, 4, 6]])
    write_geometry(str(path), coords, np.array([[0, 1, 2]]),
                   volume_info={"head": [2, 0, 20], "valid": "1  # volume info valid",
                                "filename": "t1.mgz", "volume": [10, 10, 10],
                                "voxelsize": [1, 1, 1], "xras": [-1, 0, 0], "yras": [0, 0, -1],
                                "zras": [0, 1, 0], "cras": [-10, -20, 5]})
    verts, _tris = _decode_surface(ov.overlay_payload(str(path), _volume(tmp_path))[1])
    assert np.allclose(verts[0], [0, 0, 0]) and np.allclose(verts[2], [0, 2, 2])


def test_a_freesurfer_surface_without_cras_is_refused(tmp_path):
    from nibabel.freesurfer import write_geometry
    path = tmp_path / "rh.pial"
    write_geometry(str(path), np.zeros((3, 3)), np.array([[0, 1, 2]]))
    with pytest.raises(ov.OverlayError, match="cras"):
        ov.overlay_payload(str(path), _volume(tmp_path))


@pytest.mark.parametrize("suffix", [".tck", ".trk"])
def test_tracts_arrive_in_voxels_and_are_thinned(tmp_path, monkeypatch, suffix):
    streamlines = [np.array([[-10.0, -20, 5], [-8, -18, 8]], np.float32) for _ in range(10)]
    tractogram = nib.streamlines.Tractogram(streamlines, affine_to_rasmm=np.eye(4))
    path = tmp_path / f"cst{suffix}"
    if suffix == ".trk":
        header = {nib.streamlines.Field.VOXEL_TO_RASMM: AFFINE,
                  nib.streamlines.Field.DIMENSIONS: (10, 10, 10),
                  nib.streamlines.Field.VOXEL_SIZES: (2.0, 2.0, 3.0)}
        nib.streamlines.save(tractogram, str(path), header=header)
    else:
        nib.streamlines.save(tractogram, str(path))
    monkeypatch.setattr(ov, "MAX_TRACT_POINTS", 10)
    kind, payload, info = ov.overlay_payload(str(path), _volume(tmp_path))
    count, points = struct.unpack("<II", payload[:8])
    assert kind == "tracts" and info["total"] == 10 and count == 5 and points == 10
    pts = np.frombuffer(payload, "<f4", points * 3, 8 + count * 4).reshape(-1, 3)
    assert np.allclose(pts[:2], [[0, 0, 0], [1, 1, 1]], atol=1e-4)


def test_other_files_are_not_overlays():
    with pytest.raises(ov.OverlayError, match="not a surface"):
        ov.overlay_kind("notes.txt")


# -- transforms -------------------------------------------------------------------

def test_a_plain_matrix_file_is_read_as_ras(tmp_path):
    path = tmp_path / "t.txt"
    path.write_text("# baseline to follow-up\n1 0 0 5\n0 1 0 0\n0 0 1 -2\n0 0 0 1\n")
    assert ov.read_transform(str(path))[:3, 3].tolist() == [5, 0, -2]


def test_an_itk_transform_is_converted_from_lps(tmp_path):
    path = tmp_path / "reg.txt"
    path.write_text("#Insight Transform File V1.0\n#Transform 0\n"
                    "Transform: AffineTransform_double_3_3\n"
                    "Parameters: 1 0 0 0 1 0 0 0 1 1 2 3\nFixedParameters: 10 10 10\n")
    matrix = ov.read_transform(str(path))
    # An LPS shift of (1, 2, 3) is (-1, -2, 3) in RAS; a pure shift ignores the centre.
    assert np.allclose(ov.map_point(matrix, [0, 0, 0]), [-1, -2, 3])
    rotation = tmp_path / "rot.txt"
    rotation.write_text("#Insight Transform File V1.0\nTransform: AffineTransform_double_3_3\n"
                        "Parameters: 0 -1 0 1 0 0 0 0 1 0 0 0\nFixedParameters: 0 0 0\n")
    # 90 degrees about z in LPS: LPS (1, 0, 0) -> (0, 1, 0); in RAS (-1, 0, 0) -> (0, -1, 0).
    assert np.allclose(ov.map_point(ov.read_transform(str(rotation)), [-1, 0, 0]), [0, -1, 0])


@pytest.mark.parametrize("text, message", [
    ("1 0 0\n0 1 0\n", "4 x 4"),
    ("0 0 0 0\n0 0 0 0\n0 0 0 0\n0 0 0 1\n", "singular"),
    ("#Insight Transform File V1.0\nTransform: BSplineTransform_double_3_3\nParameters: 1\n",
     "single affine"),
    ("#Insight Transform File V1.0\nTransform: Euler3DTransform_double_3_3\nParameters: 0 0 0 0 0 0\n",
     "AffineTransform"),
])
def test_bad_transforms_are_refused(tmp_path, text, message):
    path = tmp_path / "bad.txt"
    path.write_text(text)
    with pytest.raises(ov.OverlayError, match=message):
        ov.read_transform(str(path))


# -- limits (potato-skill review, 2026-12-08) ---------------------------------------

def test_one_grow_per_user_and_two_on_the_server():
    from potato.media.volume_tools import ToolBusy, grow_cut_slot
    with grow_cut_slot("ann1"):
        with pytest.raises(ToolBusy, match="your last Grow"):
            with grow_cut_slot("ann1"):
                pass
        with grow_cut_slot("ann2"):
            with pytest.raises(ToolBusy, match="other labels"):
                with grow_cut_slot("ann3"):
                    pass
    # Every slot is free again, including after a refusal.
    with grow_cut_slot("ann1"), grow_cut_slot("ann3"):
        pass


def test_an_oversized_overlay_is_refused_before_it_is_read(tmp_path, monkeypatch):
    path = tmp_path / "huge.tck"
    path.write_bytes(b"\0" * 2048)                              # not a valid file: never parsed
    monkeypatch.setattr(ov, "MAX_OVERLAY_BYTES", 1024)
    with pytest.raises(ov.OverlayError, match="more than the"):
        ov.overlay_payload(str(path), None)
