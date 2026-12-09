"""
Volume readers beyond NIfTI (potato/media/volumes.py): NRRD, MetaImage,
Analyze 7.5 and MINC 1/2.

Each file is written here from one array and one LPS affine, the way the
format's own tools write it, and must read back as the same canonical volume
as the NIfTI written from that array and affine: same voxels, same RAS
affine, same spacing. The known-voxel check does not lean on the NIfTI
reader: a voxel with a unique value must sit where the affine the test wrote
puts it.
"""

import bz2
import gzip
import os
import zlib
from pathlib import Path

import numpy as np
import pytest

nib = pytest.importorskip("nibabel")

from potato.media import volumes as vol  # noqa: E402
from tests.helpers.test_utils import create_test_directory  # noqa: E402

SHAPE = (7, 9, 11)                       # file axes 0, 1, 2
LPS_TO_RAS = np.diag([-1.0, -1.0, 1.0, 1.0])


def _rotation(degrees):
    t = np.radians(degrees)
    return np.array([[np.cos(t), -np.sin(t), 0], [np.sin(t), np.cos(t), 0], [0, 0, 1]])


def _lps_affine(kind):
    """Voxel -> LPS mm for a few orientations a scanner writes."""
    affine = np.eye(4)
    if kind == "axial":                  # DICOM's usual: +L, +P, +S
        affine[:3, :3] = np.diag([0.8, 1.2, 2.5])
    elif kind == "sagittal":             # axis 0 runs foot to head, axis 2 right to left
        affine[:3, :3] = np.column_stack([[0, 0, 2.0], [0, -0.9, 0], [1.5, 0, 0]])
    elif kind == "oblique":              # a 7 degree in-plane rotation
        affine[:3, :3] = _rotation(7) @ np.diag([0.8, 1.2, 2.5])
    affine[:3, 3] = [-30.5, 12.25, -60.0]
    return affine


def _array():
    # Unique values, so a voxel can be found by its value.
    return (np.arange(np.prod(SHAPE)).reshape(SHAPE) * 3 - 500).astype(np.int16)


def _nifti(folder, data, lps):
    path = Path(folder) / "reference.nii.gz"
    nib.save(nib.Nifti1Image(data, LPS_TO_RAS @ lps), str(path))
    return vol.read_volume(str(path))


def _assert_same(volume, reference, data, lps):
    assert volume.shape == reference.shape
    assert np.allclose(volume.affine, reference.affine, atol=1e-5)
    assert np.allclose(volume.spacing, reference.spacing, atol=1e-5)
    assert np.array_equal(volume.data, reference.data)
    # A known voxel, from the affine the test wrote, not from any reader.
    source_index = (2, 3, 4)
    value = float(data[source_index])
    found = np.argwhere(volume.data == value)
    assert len(found) == 1
    world = (volume.affine @ np.r_[found[0], 1.0])[:3]
    expected = (LPS_TO_RAS @ lps @ np.r_[source_index, 1.0])[:3]
    assert np.allclose(world, expected, atol=1e-4)


# -- writers ------------------------------------------------------------------

def write_nrrd(path, data, lps, *, space="left-posterior-superior", encoding="raw",
               detached=False, endian="little", byte_skip=0, extra=()):
    flips = {"left-posterior-superior": (1, 1, 1), "right-anterior-superior": (-1, -1, 1),
             "left-anterior-superior": (1, -1, 1)}[space]
    world = np.diag(list(flips) + [1]) @ lps        # LPS -> the named space
    dtype = {"int16": "short", "float32": "float"}[str(data.dtype)]
    payload = data.astype(data.dtype.newbyteorder("<" if endian == "little" else ">")) \
        .ravel(order="F").tobytes()
    payload = b"\0" * byte_skip + payload
    if encoding == "gzip":
        payload = gzip.compress(payload)
    elif encoding == "bzip2":
        payload = bz2.compress(payload)
    vectors = " ".join("(" + ",".join(f"{v:.10g}" for v in world[:3, n]) + ")" for n in range(3))
    lines = ["NRRD0004", "# Complete NRRD file format specification at:",
             f"type: {dtype}", "dimension: 3", f"space: {space}",
             "sizes: " + " ".join(str(n) for n in data.shape),
             f"space directions: {vectors}", "kinds: domain domain domain",
             f"endian: {endian}", f"encoding: {encoding}",
             "space origin: (" + ",".join(f"{v:.10g}" for v in world[:3, 3]) + ")",
             # Free text a NRRD header can carry; never read.
             "patient name:=Doe^Jane", *extra]
    if byte_skip:
        lines.append(f"byte skip: {byte_skip}")
    path = Path(path)
    if detached:
        data_name = path.stem + {"gzip": ".raw.gz", "bzip2": ".raw.bz2"}.get(encoding, ".raw")
        (path.parent / data_name).write_bytes(payload)
        path.write_text("\n".join(lines + [f"data file: {data_name}"]) + "\n")
    else:
        path.write_bytes(("\n".join(lines) + "\n\n").encode() + payload)
    return path


def write_metaimage(path, data, lps, *, compressed=False, detached=False, msb=False):
    spacing = np.linalg.norm(lps[:3, :3], axis=0)
    directions = lps[:3, :3] / spacing                     # columns: axis directions
    dtype = {"int16": "MET_SHORT", "float32": "MET_FLOAT"}[str(data.dtype)]
    payload = data.astype(data.dtype.newbyteorder(">" if msb else "<")).ravel(order="F").tobytes()
    if compressed:
        payload = zlib.compress(payload)
    path = Path(path)
    data_name = "LOCAL"
    if detached:
        data_name = path.stem + (".zraw" if compressed else ".raw")
        (path.parent / data_name).write_bytes(payload)
    lines = ["ObjectType = Image", "NDims = 3", "BinaryData = True",
             f"BinaryDataByteOrderMSB = {msb}", f"CompressedData = {compressed}",
             # ITK writes each axis's direction in turn: the matrix's columns.
             "TransformMatrix = " + " ".join(f"{v:.10g}" for v in directions.T.ravel()),
             "Offset = " + " ".join(f"{v:.10g}" for v in lps[:3, 3]),
             "CenterOfRotation = 0 0 0", "AnatomicalOrientation = RAI",
             "ElementSpacing = " + " ".join(f"{v:.10g}" for v in spacing),
             "DimSize = " + " ".join(str(n) for n in data.shape),
             f"ElementType = {dtype}", f"ElementDataFile = {data_name}"]
    if compressed:
        lines.insert(5, f"CompressedDataSize = {len(payload)}")
    text = ("\n".join(lines) + "\n").encode()
    path.write_bytes(text if detached else text + payload)
    return path


def write_minc1(path, data, lps):
    """MINC 1 (NetCDF classic), dimensions in file order zspace, yspace,
    xspace with the data's axis 0 as xspace. World space is RAS."""
    from scipy.io import netcdf_file
    ras = LPS_TO_RAS @ lps
    names = ("xspace", "yspace", "zspace")
    with netcdf_file(str(path), "w", version=1) as f:
        for n, name in enumerate(names):
            f.createDimension(name, data.shape[n])
        for n, name in enumerate(names):
            column = ras[:3, n]
            step = float(np.linalg.norm(column))
            var = f.createVariable(name, "d", ())
            var.step = step
            cosines = column / step
            # MINC start is along the direction cosines: origin = R @ starts.
            var.direction_cosines = cosines
            var.spacing = b"regular__"
        rotation = np.column_stack([ras[:3, n] / np.linalg.norm(ras[:3, n]) for n in range(3)])
        starts = np.linalg.solve(rotation, ras[:3, 3])
        for n, name in enumerate(names):
            f.variables[name].start = float(starts[n])
        image = f.createVariable("image", "f", names[::-1])
        image[:] = data.astype(np.float32).transpose(2, 1, 0)
        image.patient_name = b"Doe^Jane"
        for extreme in ("image-max", "image-min"):
            v = f.createVariable(extreme, "d", ())
            v[()] = float(data.max() if extreme == "image-max" else data.min())
    return Path(path)


def write_minc2(path, data, lps):
    h5py = pytest.importorskip("h5py")
    ras = LPS_TO_RAS @ lps
    names = ("xspace", "yspace", "zspace")
    rotation = np.column_stack([ras[:3, n] / np.linalg.norm(ras[:3, n]) for n in range(3)])
    starts = np.linalg.solve(rotation, ras[:3, 3])
    with h5py.File(str(path), "w") as f:
        minc = f.create_group("minc-2.0")
        dims = minc.create_group("dimensions")
        for n, name in enumerate(names):
            d = dims.create_dataset(name, data=0)
            d.attrs["step"] = float(np.linalg.norm(ras[:3, n]))
            d.attrs["start"] = float(starts[n])
            d.attrs["direction_cosines"] = rotation[:, n]
            d.attrs["spacing"] = np.bytes_(b"regular__")
        group = minc.create_group("image").create_group("0")
        image = group.create_dataset("image", data=data.astype(np.float32).transpose(2, 1, 0))
        image.attrs["dimorder"] = np.bytes_(b"zspace,yspace,xspace")
        group.create_dataset("image-max", data=float(data.max()))
        group.create_dataset("image-min", data=float(data.min()))
        info = minc.create_group("info")
        info.attrs["patient_name"] = b"Doe^Jane"
    return Path(path)


@pytest.fixture(scope="module")
def folder():
    return create_test_directory("volume_formats_readers")


# -- NRRD ---------------------------------------------------------------------

class TestNrrd:
    @pytest.mark.parametrize("orientation", ["axial", "sagittal", "oblique"])
    @pytest.mark.parametrize("space", ["left-posterior-superior", "right-anterior-superior",
                                       "left-anterior-superior"])
    def test_reads_as_the_equivalent_nifti(self, folder, orientation, space):
        data, lps = _array(), _lps_affine(orientation)
        sub = Path(folder) / f"nrrd_{orientation}_{space[:4]}"
        sub.mkdir(exist_ok=True)
        path = write_nrrd(sub / "v.nrrd", data, lps, space=space)
        _assert_same(vol.read_volume(str(path)), _nifti(sub, data, lps), data, lps)

    @pytest.mark.parametrize("encoding", ["raw", "gzip", "bzip2"])
    @pytest.mark.parametrize("detached", [False, True])
    def test_encodings_and_detached_data(self, folder, encoding, detached):
        data, lps = _array().astype(np.float32) / 4, _lps_affine("axial")
        sub = Path(folder) / f"nrrd_{encoding}_{detached}"
        sub.mkdir(exist_ok=True)
        path = write_nrrd(sub / ("v.nhdr" if detached else "v.nrrd"), data, lps,
                          encoding=encoding, detached=detached,
                          endian="big")
        _assert_same(vol.read_volume(str(path)), _nifti(sub, data, lps), data, lps)

    def test_byte_skip_is_honoured(self, folder):
        data, lps = _array(), _lps_affine("axial")
        sub = Path(folder) / "nrrd_skip"
        sub.mkdir(exist_ok=True)
        path = write_nrrd(sub / "v.nrrd", data, lps, byte_skip=16)
        _assert_same(vol.read_volume(str(path)), _nifti(sub, data, lps), data, lps)

    def test_a_data_file_outside_the_header_directory_is_refused(self, folder):
        sub = Path(folder) / "nrrd_escape"
        (sub / "inner").mkdir(parents=True, exist_ok=True)
        (sub / "secret.raw").write_bytes(b"\0" * (2 * int(np.prod(SHAPE))))
        header = sub / "inner" / "v.nhdr"
        header.write_text("NRRD0004\ntype: short\ndimension: 3\nsizes: 7 9 11\n"
                          "endian: little\nencoding: raw\ndata file: ../secret.raw\n")
        with pytest.raises(vol.VolumeError, match="outside the header's directory"):
            vol.read_volume(str(header))

    def test_a_short_file_is_refused_with_the_counts(self, folder):
        data, lps = _array(), _lps_affine("axial")
        sub = Path(folder) / "nrrd_short"
        sub.mkdir(exist_ok=True)
        path = write_nrrd(sub / "v.nrrd", data, lps)
        path.write_bytes(path.read_bytes()[:-10])
        with pytest.raises(vol.VolumeError, match="bytes of voxel data"):
            vol.read_volume(str(path))

    def test_a_gzip_bomb_is_inflated_only_as_far_as_the_header_says(self, folder):
        # 50 MB of zeros declared as a 7x9x11 short volume: only 1,386
        # bytes are inflated.
        sub = Path(folder) / "nrrd_bomb"
        sub.mkdir(exist_ok=True)
        path = sub / "v.nrrd"
        header = ("NRRD0004\ntype: short\ndimension: 3\nsizes: 7 9 11\nendian: little\n"
                  "encoding: gzip\nspacings: 1 1 1\n\n").encode()
        path.write_bytes(header + gzip.compress(b"\0" * 50_000_000))
        import tracemalloc
        tracemalloc.start()
        try:
            volume = vol.read_volume(str(path))
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert volume.shape == (7, 9, 11)
        assert peak < 10_000_000, f"inflated {peak:,} bytes for a 1,386-byte volume"

    def test_a_fourth_axis_with_no_direction_becomes_frames(self, folder):
        sub = Path(folder) / "nrrd_4d"
        sub.mkdir(exist_ok=True)
        data = np.stack([_array(), _array() + 1], axis=0)         # frames first
        lps = _lps_affine("axial")
        vectors = " ".join("(" + ",".join(f"{v:g}" for v in lps[:3, n]) + ")" for n in range(3))
        header = ("NRRD0004\ntype: short\ndimension: 4\nspace: left-posterior-superior\n"
                  "sizes: 2 7 9 11\nspace directions: none " + vectors + "\n"
                  "kinds: list domain domain domain\nendian: little\nencoding: raw\n"
                  "space origin: (" + ",".join(f"{v:g}" for v in lps[:3, 3]) + ")\n\n")
        path = sub / "v.nrrd"
        path.write_bytes(header.encode() + data.ravel(order="F").astype("<i2").tobytes())
        volume = vol.read_volume(str(path))
        assert volume.frame_count == 2
        reference = _nifti(sub, data[0], lps)
        assert np.array_equal(volume.data, reference.data)
        assert np.array_equal(vol.frame_of(volume, 1).data, reference.data + 1)


# -- MetaImage ----------------------------------------------------------------

class TestMetaImage:
    @pytest.mark.parametrize("orientation", ["axial", "sagittal", "oblique"])
    @pytest.mark.parametrize("compressed", [False, True])
    def test_mha_reads_as_the_equivalent_nifti(self, folder, orientation, compressed):
        data, lps = _array(), _lps_affine(orientation)
        sub = Path(folder) / f"mha_{orientation}_{compressed}"
        sub.mkdir(exist_ok=True)
        path = write_metaimage(sub / "v.mha", data, lps, compressed=compressed)
        _assert_same(vol.read_volume(str(path)), _nifti(sub, data, lps), data, lps)

    @pytest.mark.parametrize("compressed", [False, True])
    def test_mhd_with_a_detached_data_file(self, folder, compressed):
        data, lps = _array().astype(np.float32) * 0.5, _lps_affine("sagittal")
        sub = Path(folder) / f"mhd_{compressed}"
        sub.mkdir(exist_ok=True)
        path = write_metaimage(sub / "v.mhd", data, lps, compressed=compressed,
                               detached=True, msb=True)
        _assert_same(vol.read_volume(str(path)), _nifti(sub, data, lps), data, lps)

    def test_an_element_data_file_outside_the_directory_is_refused(self, folder):
        sub = Path(folder) / "mhd_escape"
        sub.mkdir(exist_ok=True)
        header = sub / "v.mhd"
        header.write_text("ObjectType = Image\nNDims = 3\nDimSize = 2 2 2\n"
                          "ElementType = MET_UCHAR\nElementDataFile = /etc/hosts\n")
        with pytest.raises(vol.VolumeError, match="outside the header's directory"):
            vol.read_volume(str(header))

    def test_a_vector_image_is_refused(self, folder):
        sub = Path(folder) / "mha_vector"
        sub.mkdir(exist_ok=True)
        path = sub / "v.mha"
        path.write_bytes(b"ObjectType = Image\nNDims = 3\nDimSize = 2 2 2\n"
                         b"ElementNumberOfChannels = 3\nElementType = MET_UCHAR\n"
                         b"ElementDataFile = LOCAL\n" + b"\0" * 24)
        with pytest.raises(vol.VolumeError, match="values per voxel"):
            vol.read_volume(str(path))


# -- Analyze 7.5 and MINC through nibabel -------------------------------------

class TestNibabelFormats:
    def test_analyze_reads_as_nibabel_reads_it(self, folder):
        sub = Path(folder) / "analyze"
        sub.mkdir(exist_ok=True)
        data = _array()
        # SPM's Analyze keeps an origin and voxel sizes; x is flipped (the
        # radiological default nibabel assumes for Analyze).
        affine = np.array([[-0.8, 0, 0, 2.4], [0, 1.2, 0, -4.8], [0, 0, 2.5, -10.0], [0, 0, 0, 1]])
        image = nib.Spm2AnalyzeImage(data, affine)
        image.header["descrip"] = b"Doe^Jane scan"
        nib.save(image, str(sub / "v.hdr"))
        assert (sub / "v.img").exists()
        expected = nib.load(str(sub / "v.hdr")).affine
        volume = vol.read_volume(str(sub / "v.hdr"))
        lps = LPS_TO_RAS @ expected                  # the test helpers speak LPS
        _assert_same(volume, _nifti(sub, data, lps), data, lps)
        # Asking for the .img reads the same pair.
        assert np.array_equal(vol.read_volume(str(sub / "v.img")).data, volume.data)

    @pytest.mark.parametrize("orientation", ["axial", "sagittal", "oblique"])
    def test_minc1_reads_as_the_equivalent_nifti(self, folder, orientation):
        data, lps = _array(), _lps_affine(orientation)
        sub = Path(folder) / f"minc1_{orientation}"
        sub.mkdir(exist_ok=True)
        path = write_minc1(sub / "v.mnc", data, lps)
        _assert_same(vol.read_volume(str(path)), _nifti(sub, data, lps), data, lps)

    @pytest.mark.parametrize("orientation", ["axial", "oblique"])
    def test_minc2_reads_as_the_equivalent_nifti(self, folder, orientation):
        data, lps = _array(), _lps_affine(orientation)
        sub = Path(folder) / f"minc2_{orientation}"
        sub.mkdir(exist_ok=True)
        path = write_minc2(sub / "v.mnc", data, lps)
        _assert_same(vol.read_volume(str(path)), _nifti(sub, data, lps), data, lps)

    def test_minc2_without_h5py_names_the_install(self, folder, monkeypatch):
        import builtins
        data, lps = _array(), _lps_affine("axial")
        sub = Path(folder) / "minc2_noh5py"
        sub.mkdir(exist_ok=True)
        path = write_minc2(sub / "v.mnc", data, lps)
        real_import = builtins.__import__

        def no_h5py(name, *args, **kwargs):
            if name == "h5py":
                raise ImportError("No module named 'h5py'")
            return real_import(name, *args, **kwargs)
        monkeypatch.setattr(builtins, "__import__", no_h5py)
        with pytest.raises(vol.VolumeError, match="needs h5py"):
            vol.read_volume(str(path))


def test_unknown_suffix_lists_what_is_read(folder):
    path = Path(folder) / "v.vtk"
    path.write_bytes(b"x")
    with pytest.raises(vol.VolumeError, match="NRRD .nrrd/.nhdr, MetaImage .mha/.mhd"):
        vol.read_volume(str(path))


def test_masks_painted_on_a_nrrd_export_in_its_own_geometry(folder):
    """The NIfTI label export of a mask on a NRRD volume lands on the
    voxels of the source file: same affine, same voxel order."""
    from potato.media import volume_masks as vm
    data, lps = _array(), _lps_affine("sagittal")
    sub = Path(folder) / "nrrd_export"
    sub.mkdir(exist_ok=True)
    volume = vol.read_volume(str(write_nrrd(sub / "v.nrrd", data, lps)))
    mask = np.zeros(volume.shape, np.uint8)
    value = float(data[2, 3, 4])
    mask[tuple(np.argwhere(volume.data == value)[0])] = 1
    out = sub / "labels.nii.gz"
    out.write_bytes(vm.to_nifti_bytes(mask, volume))
    written = nib.load(str(out))
    assert np.allclose(written.affine, LPS_TO_RAS @ lps, atol=1e-5)
    assert tuple(np.argwhere(np.asanyarray(written.dataobj) == 1)[0]) == (2, 3, 4)
