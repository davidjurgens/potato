"""
3D medical volumes: NIfTI files and DICOM series, read into one geometry.

Every volume becomes a nibabel image in the closest canonical orientation,
RAS+: voxel index i grows toward the patient's Right, j toward Anterior, k
toward Superior. Working in one orientation means the three views are always
anatomical whatever the scanner wrote, and the mask a browser paints lands in
the same voxels for a DICOM series and for the NIfTI conversion of it.
``to_source_order`` puts a canonical array back into the file's own voxel
order for export.

Views are drawn in radiological convention -- the patient's right on the
viewer's left -- and the same index mapping lives in volume-annotation.js:

* axial (k fixed):    row r -> j = nJ-1-r,  column c -> i = nI-1-c
* coronal (j fixed):  row r -> k = nK-1-r,  column c -> i = nI-1-c
* sagittal (i fixed): row r -> k = nK-1-r,  column c -> j = nJ-1-c

DICOM headers carry patient information. Only the tags an administrator
lists in ``display_tags`` reach an annotator, and the identifying ones
(DICOM PS3.15 basic profile) only when also listed in
``allow_identifying_tags``.

Needs the optional extra: ``pip install 'potato-annotation[volumes]'``.
"""

from __future__ import annotations

import io
import logging
import os
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

logger = logging.getLogger(__name__)

INSTALL_HINT = "Volumes need pydicom and nibabel: pip install 'potato-annotation[volumes]'"

NIFTI_SUFFIXES = (".nii", ".nii.gz")
#: FreeSurfer's own formats: compressed and plain MGH. nibabel reads both.
MGH_SUFFIXES = (".mgz", ".mgh")
#: NRRD (3D Slicer, ITK): one file, or a .nhdr header naming its data file.
NRRD_SUFFIXES = (".nrrd", ".nhdr")
#: MetaImage (ITK, many challenge datasets): one file, or a .mhd header
#: naming its data file.
METAIMAGE_SUFFIXES = (".mha", ".mhd")
#: Analyze 7.5 and NIfTI pairs: a .hdr header beside an .img data file.
ANALYZE_SUFFIXES = (".hdr", ".img", ".hdr.gz", ".img.gz")
#: MINC 1 (NetCDF) and MINC 2 (HDF5), the Montreal Neurological Institute's format.
MINC_SUFFIXES = (".mnc",)
#: MINC is often stored gzipped; the reader does not take these, but /media/
#: must not hand them out either.
MINC_GZ_SUFFIXES = (".mnc.gz",)
VOLUME_FILE_SUFFIXES = (NIFTI_SUFFIXES + MGH_SUFFIXES + NRRD_SUFFIXES + METAIMAGE_SUFFIXES
                        + ANALYZE_SUFFIXES + MINC_SUFFIXES)

#: Headers that carry free text (patient names in NRRD key/value pairs, MINC
#: attributes, an Analyze descrip, a recording's patient field) and must not
#: be served whole through /media/. Data files that only make sense beside
#: one of these headers are in RAW_PAIRED_SUFFIXES.
RAW_HEADER_SUFFIXES = (
    NIFTI_SUFFIXES + MGH_SUFFIXES + NRRD_SUFFIXES + METAIMAGE_SUFFIXES
    + (".hdr", ".hdr.gz") + MINC_SUFFIXES + MINC_GZ_SUFFIXES
    # Clinical signals: EDF/EDF+/BDF (patient and recording fields), WFDB
    # headers, BrainVision header and marker files and its data, EEGLAB's
    # MATLAB dataset and its data, GDF.
    + (".edf", ".bdf", ".gdf", ".hea", ".vhdr", ".vmrk", ".eeg", ".set", ".fdt"))
#: A data file whose suffix is used by other things too, refused only when
#: the header it belongs to sits beside it: {data suffix: header suffixes}.
RAW_PAIRED_SUFFIXES = {
    ".img": (".hdr",), ".img.gz": (".hdr.gz", ".hdr"),            # Analyze / NIfTI pair
    ".dat": (".hea",), ".atr": (".hea",),                         # WFDB signal, annotations
}
#: An HL7 aECG file is XML like any other; it is recognised by its root
#: element, searched for in the first ``_AECG_SCAN`` bytes (a comment or
#: DOCTYPE can push the root well past the start). A match inside a comment
#: refuses an ordinary XML file, which errs the safe way.
_AECG_ROOT = re.compile(rb"<(?:[\w.-]+:)?AnnotatedECG[\s/>]")
_AECG_SCAN = 1 << 20
AXES = ("axial", "coronal", "sagittal")

#: Window presets (center, width) by modality.
PRESETS = {
    "CT": [("Soft tissue", 40, 400), ("Lung", -600, 1500), ("Bone", 400, 1800),
           ("Brain", 40, 80)],
}

#: Windows from the volume's own intensity percentiles, for everything but
#: CT: MR and PET values have no fixed scale (an MR's numbers depend on the
#: scanner and sequence), so a fixed centre and width means nothing.
PERCENTILE_PRESETS = [("Narrow (5-95%)", 5.0, 95.0), ("Wide (0.5-99.5%)", 0.5, 99.5)]

#: Attributes DICOM PS3.15's basic confidentiality profile removes or
#: replaces. They never reach an annotator unless an administrator names them
#: in ``allow_identifying_tags`` as well as ``display_tags``.
IDENTIFYING_TAGS = frozenset({
    "PatientName", "PatientID", "IssuerOfPatientID", "OtherPatientIDs",
    "OtherPatientIDsSequence", "OtherPatientNames", "PatientBirthName",
    "PatientBirthDate", "PatientBirthTime", "PatientSex", "PatientAge",
    "PatientSize", "PatientWeight", "PatientAddress", "PatientTelephoneNumbers",
    "PatientMotherBirthName", "MedicalRecordLocator", "EthnicGroup", "Occupation",
    "AdditionalPatientHistory", "PatientComments", "MilitaryRank",
    "BranchOfService", "CountryOfResidence", "RegionOfResidence",
    "InstitutionName", "InstitutionAddress", "InstitutionalDepartmentName",
    "ReferringPhysicianName", "ReferringPhysicianAddress",
    "ReferringPhysicianTelephoneNumbers", "PerformingPhysicianName",
    "NameOfPhysiciansReadingStudy", "PhysiciansOfRecord", "OperatorsName",
    "RequestingPhysician", "AccessionNumber", "StudyID", "StudyDate",
    "SeriesDate", "AcquisitionDate", "ContentDate", "StudyTime", "SeriesTime",
    "AcquisitionTime", "ContentTime", "AcquisitionDateTime", "StationName",
    "DeviceSerialNumber", "StudyInstanceUID", "SeriesInstanceUID",
    "SOPInstanceUID", "FrameOfReferenceUID", "StudyDescription",
    "SeriesDescription", "ProtocolName", "ImageComments",
    "RequestAttributesSequence", "PerformedProcedureStepDescription",
})


class VolumeError(Exception):
    """A volume that cannot be read. The message says why and what to do."""


#: The most voxels a volume may have. Volumes are held in memory as float32
#: (4 bytes a voxel, so this is 1.2 GB), and a .nii.gz or .mgz is a
#: compressed file that can expand far past its size on disk. Checked from
#: the header, before the voxels are read.
MAX_VOXELS = 300_000_000


def _check_size(shape, name: str) -> None:
    count = 1
    for n in shape:
        count *= max(int(n), 1)
    if count > MAX_VOXELS:
        raise VolumeError(f"{name} has {count:,} voxels (shape {list(shape)}), more than "
                          f"{MAX_VOXELS:,}. Crop or downsample it first")


def volumes_available() -> bool:
    try:
        import nibabel  # noqa: F401
        import pydicom  # noqa: F401
        return True
    except ImportError:
        return False


@dataclass
class Volume:
    """A volume in canonical RAS+ voxel order, data[i, j, k]."""
    data: np.ndarray
    affine: np.ndarray                  # voxel (i, j, k, 1) -> RAS mm
    spacing: Tuple[float, float, float]
    kind: str                           # "nifti" | "dicom"
    modality: str = ""
    dicom_windows: List[Tuple[float, float]] = field(default_factory=list)
    #: The first DICOM slice's header, without pixel data (tags on request).
    header: Any = None
    #: DICOM source files in canonical k order, for SEG export.
    dicom_files: List[str] = field(default_factory=list)
    #: For a multi-frame (enhanced) source: the single file's frame index of
    #: each slice in canonical k order; None for a classic series.
    dicom_frames: Optional[List[int]] = None
    #: nibabel orientation of the source, to put a mask back into it.
    source_ornt: Any = None
    source_shape: Tuple[int, ...] = ()
    #: The source file's own voxel -> RAS affine, for exports in its order.
    source_affine: Any = None
    #: A 4D source (fMRI, DCE, cardiac cine): every frame, [i, j, k, t], in
    #: canonical order. ``data`` is frame 0; ``frame_of`` gives the others.
    #: None for a 3D source.
    frames_data: Optional[np.ndarray] = None

    @property
    def shape(self) -> Tuple[int, int, int]:
        return tuple(int(n) for n in self.data.shape[:3])

    @property
    def frame_count(self) -> int:
        return 1 if self.frames_data is None else int(self.frames_data.shape[3])


# -- raw files -------------------------------------------------------------

def is_raw_medical_file(path: str) -> bool:
    """A medical image or recording file, which /media/ must not hand out as-is.

    DICOM is recognised by its "DICM" preamble marker at byte 128, so a
    file without a .dcm suffix is caught too; NIfTI by suffix or by its
    single-file magic; NRRD, MetaImage, Analyze, MINC, EDF/BDF, WFDB,
    BrainVision and EEGLAB files by suffix (RAW_HEADER_SUFFIXES), and a data
    file with a common suffix (.img, .dat) when its header sits beside it.
    NRRD, EDF and BDF are also recognised by their magic, and HL7 aECG XML by
    its root element. All of them carry header text (patient tags, NIfTI's
    free descrip / aux_file / db_name fields, NRRD key/value pairs, an EDF
    patient field) that the volume and signal routes never pass on.
    """
    lowered = str(path).lower()
    if lowered.endswith(RAW_HEADER_SUFFIXES):
        return True
    for suffix, headers in RAW_PAIRED_SUFFIXES.items():
        if lowered.endswith(suffix):
            stem = str(path)[:-len(suffix)]
            if any(os.path.exists(stem + header) or os.path.exists(stem + header.upper())
                   for header in headers):
                return True
    try:
        with open(path, "rb") as handle:
            head = handle.read(352)
            if lowered.endswith(".xml"):
                head += handle.read(_AECG_SCAN)
    except OSError:
        return False
    if len(head) >= 132 and head[128:132] == b"DICM":
        return True
    if head.startswith(b"NRRD000"):
        return True
    if head.startswith((b"\xffBIOSEMI", b"0       ")) and len(head) >= 256 \
            and head[184:192].strip().isdigit():
        # BDF, and EDF (whose version field is "0" and seven spaces); bytes
        # 184-191 are the header's length in ASCII digits in both.
        return True
    if lowered.endswith(".xml") and _AECG_ROOT.search(head):
        return True
    return len(head) >= 348 and head[344:348] in (b"n+1\0", b"n+2\0")


# -- reading ---------------------------------------------------------------

def is_volume_path(path: str) -> bool:
    lowered = path.lower()
    if lowered.endswith(VOLUME_FILE_SUFFIXES):
        return True
    return os.path.isdir(path)


def _require():
    try:
        import nibabel  # noqa: F401
        import pydicom  # noqa: F401
    except ImportError as exc:
        raise VolumeError(INSTALL_HINT) from exc


def read_volume(path: str) -> Volume:
    """Read a volume file (NIfTI, MGH/MGZ, NRRD, MetaImage, Analyze, MINC)
    or a directory holding one DICOM series. A file needs only nibabel: a
    training host with no pydicom reads them all the same."""
    if os.path.isdir(path):
        _require()
        return _read_dicom_series(path)
    lowered = str(path).lower()
    if lowered.endswith(VOLUME_FILE_SUFFIXES):
        try:
            import nibabel  # noqa: F401
        except ImportError as exc:
            raise VolumeError(INSTALL_HINT) from exc
        if lowered.endswith(NRRD_SUFFIXES):
            return _read_nrrd(path)
        if lowered.endswith(METAIMAGE_SUFFIXES):
            return _read_metaimage(path)
        return _read_nifti(path)
    raise VolumeError(f"{Path(path).name} is not a NIfTI file (.nii, .nii.gz) or another volume "
                      "file Potato reads (FreeSurfer .mgz/.mgh, NRRD .nrrd/.nhdr, MetaImage "
                      ".mha/.mhd, Analyze .hdr/.img, MINC .mnc), or a directory of DICOM files")


def _canonical(image, kind, **extra) -> Volume:
    import nibabel as nib
    from nibabel.orientations import io_orientation

    source_ornt = io_orientation(image.affine)
    canonical = nib.as_closest_canonical(image)
    data = np.asanyarray(canonical.dataobj)
    frames = None
    if data.ndim == 4 and data.shape[3] == 1:
        data = data[..., 0]
    elif data.ndim == 4:
        # Frames over time on one grid: the viewer steps through them and
        # the masks, painted on the grid, apply to every frame.
        frames = data
        data = data[..., 0]
    if data.ndim != 3:
        raise VolumeError(f"expected a 3D or 4D volume, found {data.ndim} dimensions "
                          f"(shape {data.shape})")
    zooms = tuple(float(z) for z in canonical.header.get_zooms()[:3])
    return Volume(data=data, affine=np.asarray(canonical.affine, dtype=float),
                  spacing=zooms, kind=kind, source_ornt=source_ornt,
                  source_shape=tuple(image.shape[:3]),
                  source_affine=np.asarray(image.affine, dtype=float),
                  frames_data=frames, **extra)


def frame_of(volume: Volume, frame: int) -> Volume:
    """Frame ``frame`` of a 4D volume as a Volume of its own (frame 0 is
    ``volume`` itself). Kept on the volume, so its window presets and engine
    file are computed once per frame, and dropped with it."""
    count = volume.frame_count
    if not 0 <= int(frame) < count:
        raise VolumeError(f"frame {frame} is outside 0..{count - 1}")
    if int(frame) == 0:
        return volume
    cache = getattr(volume, "_frames", None)
    if cache is None:
        cache = OrderedDict()
        object.__setattr__(volume, "_frames", cache)
    frame = int(frame)
    with _cache_lock:
        found = cache.get(frame)
        if found is not None:
            cache.move_to_end(frame)
            return found
    import dataclasses
    found = dataclasses.replace(volume, data=volume.frames_data[..., frame], frames_data=None)
    with _cache_lock:
        cache[frame] = found
        while len(cache) > 8:
            cache.popitem(last=False)
    return found


def _read_nifti(path: str) -> Volume:
    """A file nibabel reads: NIfTI, MGH/MGZ, Analyze 7.5 (or a NIfTI pair)
    and MINC 1 or 2. Only a NIfTI header is carried over; for the others the
    affine nibabel works out is all that is kept, and nothing else in their
    headers is shown or exported."""
    import nibabel as nib
    lowered = str(path).lower()
    name = Path(path).name
    if lowered.endswith(MGH_SUFFIXES):
        kind = "a FreeSurfer volume"
    elif lowered.endswith(ANALYZE_SUFFIXES):
        kind = "Analyze 7.5 or a NIfTI pair"
    elif lowered.endswith(MINC_SUFFIXES):
        kind = "MINC"
        _check_minc2_reader(path)
    else:
        kind = "NIfTI"
    try:
        image = nib.load(path)
    except Exception as exc:
        raise VolumeError(f"{name} could not be read as {kind}: {exc}") from exc
    _check_size(image.shape, name)
    try:
        data = np.asanyarray(image.dataobj).astype(np.float32)
    except Exception as exc:
        raise VolumeError(f"{name} could not be read as {kind}: {exc}") from exc
    if kind == "MINC" and data.ndim == 4:
        data = _minc_time_last(image, data, name)
    header = image.header if isinstance(image.header, nib.Nifti1Header) else None
    return _canonical(nib.Nifti1Image(data, image.affine, header), "nifti")


_HDF5_MAGIC = b"\x89HDF\r\n\x1a\n"


def _check_minc2_reader(path: str) -> None:
    """MINC 2 is HDF5, which nibabel reads only with h5py installed; without
    it nibabel says it cannot work out the file type, which names no fix."""
    try:
        with open(path, "rb") as handle:
            magic = handle.read(8)
    except OSError:
        return
    if magic != _HDF5_MAGIC:
        return
    try:
        import h5py  # noqa: F401
    except ImportError as exc:
        raise VolumeError(f"{Path(path).name} is MINC 2 (HDF5), which needs h5py: "
                          "pip install 'potato-annotation[volumes]'") from exc


def _minc_time_last(image, data: np.ndarray, name: str) -> np.ndarray:
    """A 4D MINC array with its non-spatial dimension (time) moved last.

    nibabel keeps MINC dimensions in file order, which usually puts time
    first, and its affine covers the three spatial dimensions in their order.
    """
    names = list(getattr(getattr(image.dataobj, "minc_file", None), "_dim_names", None) or [])
    if len(names) != 4:
        raise VolumeError(f"{name}: the 4D MINC file's dimensions could not be read")
    other = [n for n, dim in enumerate(names) if not str(dim).endswith("space")]
    if len(other) != 1:
        raise VolumeError(f"{name}: a 4D MINC file needs three spatial dimensions and "
                          f"one other (time); it has {names}")
    return np.moveaxis(data, other[0], -1)


# -- NRRD and MetaImage --------------------------------------------------------
#
# Small readers for the two text-headed formats ITK and 3D Slicer write, so
# neither pynrrd nor SimpleITK is needed. Each builds the voxel -> world
# affine from the header, takes it from the file's space into RAS, and hands
# the array to the same canonical step as NIfTI, so the viewer, masks, mm
# readouts and exports line up whichever format a volume arrived in.

#: The longest text header read before giving up on finding its end.
MAX_HEADER_BYTES = 1 << 20

#: Per-axis sign that takes a coordinate in a NRRD space into RAS.
_NRRD_SPACES = {
    "right-anterior-superior": (1, 1, 1), "ras": (1, 1, 1),
    "left-anterior-superior": (-1, 1, 1), "las": (-1, 1, 1),
    "left-posterior-superior": (-1, -1, 1), "lps": (-1, -1, 1),
}

_NRRD_TYPES = {}
for _names, _code in (
        (("signed char", "int8", "int8_t"), "i1"),
        (("uchar", "unsigned char", "uint8", "uint8_t"), "u1"),
        (("short", "short int", "signed short", "signed short int", "int16", "int16_t"), "i2"),
        (("ushort", "unsigned short", "unsigned short int", "uint16", "uint16_t"), "u2"),
        (("int", "signed int", "int32", "int32_t"), "i4"),
        (("uint", "unsigned int", "uint32", "uint32_t"), "u4"),
        (("longlong", "long long", "long long int", "signed long long",
          "signed long long int", "int64", "int64_t"), "i8"),
        (("ulonglong", "unsigned long long", "unsigned long long int", "uint64",
          "uint64_t"), "u8"),
        (("float",), "f4"), (("double",), "f8")):
    for _name in _names:
        _NRRD_TYPES[_name] = _code

_META_TYPES = {"MET_CHAR": "i1", "MET_UCHAR": "u1", "MET_SHORT": "i2", "MET_USHORT": "u2",
               "MET_INT": "i4", "MET_UINT": "u4", "MET_LONG": "i4", "MET_ULONG": "u4",
               "MET_LONG_LONG": "i8", "MET_ULONG_LONG": "u8", "MET_FLOAT": "f4",
               "MET_DOUBLE": "f8"}


def _header_lines(path: str, last=None) -> Tuple[List[str], int]:
    """The text header's lines and the byte offset just after it.

    The header ends at a blank line (NRRD), at the line ``last`` accepts
    (MetaImage's ElementDataFile), or at the end of a detached header file.
    """
    name = Path(path).name
    try:
        with open(path, "rb") as handle:
            head = handle.read(MAX_HEADER_BYTES + 1)
    except OSError as exc:
        raise VolumeError(f"{name} could not be read: {exc}") from exc
    lines, position = [], 0
    while position < len(head):
        end = head.find(b"\n", position)
        if end < 0:
            if len(head) > MAX_HEADER_BYTES:
                break
            end = len(head)
        line = head[position:end].rstrip(b"\r").decode("latin-1")
        position = min(end + 1, len(head))
        if line == "" and last is None:
            return lines, position
        lines.append(line)
        if last is not None and last(line):
            return lines, position
    if len(head) > MAX_HEADER_BYTES:
        raise VolumeError(f"{name}: no end to the header in its first {MAX_HEADER_BYTES:,} bytes")
    return lines, len(head)


def _data_file(header_path: str, name: str, what: str) -> str:
    """A detached data file a header names, which must sit in the header's
    own directory or below it: a header is data, and must not be able to
    point the server at any other file it can read."""
    base = os.path.dirname(os.path.realpath(header_path))
    target = os.path.realpath(os.path.join(base, name))
    if os.path.commonpath([base, target]) != base:
        raise VolumeError(f"{Path(header_path).name}: its {what} {name!r} is outside the "
                          "header's directory")
    if not os.path.isfile(target):
        raise VolumeError(f"{Path(header_path).name}: its {what} {name!r} was not found")
    return target


def _read_payload(path: str, offset: int, nbytes: int, *, compression: str = "",
                  skip: int = 0, line_skip: int = 0, name: str = "") -> bytes:
    """``nbytes`` of voxel data from ``path``.

    ``offset`` is where the data starts (or ``-1``: it is the last ``nbytes``
    of an uncompressed file). ``line_skip`` lines and then ``skip`` bytes are
    passed over before it (NRRD's "line skip" and "byte skip"; ``skip`` is
    counted after decompression, as NRRD defines it). A compressed stream is
    inflated only as far as the header says it reaches, so a small file
    cannot expand into more memory than the voxels it declares.
    """
    import bz2
    import zlib
    try:
        handle = open(path, "rb")
    except OSError as exc:
        raise VolumeError(f"{name}: the voxel data could not be opened: {exc}") from exc
    with handle:
        if offset == -1:
            if compression:
                raise VolumeError(f"{name}: a byte skip of -1 needs uncompressed data")
            size = os.fstat(handle.fileno()).st_size
            handle.seek(max(size - nbytes, 0))
        else:
            handle.seek(offset)
            for _ in range(line_skip):
                handle.readline()
            if not compression:
                handle.seek(skip, os.SEEK_CUR)
        if not compression:
            data = handle.read(nbytes)
        else:
            if compression == "gzip":
                inflater = zlib.decompressobj(47)          # zlib or gzip header
            else:
                inflater = bz2.BZ2Decompressor()
            wanted = nbytes + skip
            out = bytearray()
            pending = b""
            while len(out) < wanted:
                if not pending:
                    pending = handle.read(1 << 20)
                    if not pending:
                        break
                try:
                    if compression == "gzip":
                        out += inflater.decompress(pending, wanted - len(out))
                        pending = inflater.unconsumed_tail
                        if inflater.eof:
                            break
                    else:
                        out += inflater.decompress(pending, wanted - len(out))
                        pending = b""
                        if inflater.eof:
                            break
                except (zlib.error, OSError, EOFError) as exc:
                    raise VolumeError(f"{name}: the compressed voxel data is damaged: "
                                      f"{exc}") from exc
            data = bytes(out[skip:wanted])
    if len(data) < nbytes:
        raise VolumeError(f"{name}: the file holds {len(data):,} bytes of voxel data and the "
                          f"header describes {nbytes:,}")
    return data


def _vectors(text: str) -> List[Optional[List[float]]]:
    """NRRD vectors: ``(1,0,0) (0,1,0) none`` -> [[1, 0, 0], [0, 1, 0], None]."""
    import re
    out: List[Optional[List[float]]] = []
    for token in re.findall(r"\([^)]*\)|none", text):
        out.append(None if token == "none"
                   else [float(v) for v in token.strip("()").split(",")])
    return out


def _grid_volume(array: np.ndarray, spatial: List[int], directions: np.ndarray,
                 origin: np.ndarray, flips: Sequence[int], name: str) -> Volume:
    """A volume from an array, the indices of its three spatial axes, their
    direction vectors (with spacing) and the origin, in a world space that
    ``flips`` takes into RAS (per-axis signs)."""
    import nibabel as nib
    others = [axis for axis in range(array.ndim) if axis not in spatial]
    if len(spatial) != 3 or len(others) > 1:
        raise VolumeError(f"{name} has {array.ndim} axes, {len(spatial)} of them spatial; "
                          "a volume needs three spatial axes, and at most one other "
                          "(time, a list of frames)")
    array = np.transpose(array, list(spatial) + others)
    affine = np.eye(4)
    affine[:3, :3] = np.asarray(directions, dtype=float).T        # column n: axis n
    affine[:3, 3] = origin
    affine = np.diag(list(flips) + [1.0]) @ affine
    if not np.all(np.isfinite(affine)) or abs(np.linalg.det(affine[:3, :3])) < 1e-12:
        raise VolumeError(f"{name}: the header's axis directions do not make a 3D grid")
    return _canonical(nib.Nifti1Image(np.asarray(array, dtype=np.float32), affine), "nifti")


def _read_nrrd(path: str) -> Volume:
    """A NRRD file (.nrrd) or a detached header (.nhdr) and its data file.

    Reads ``space`` (RAS, LAS or LPS; with none named, LPS, as ITK and 3D
    Slicer take it), ``space directions`` and ``space origin``, or
    ``spacings`` with no directions; ``raw``, ``gzip``, ``bzip2`` and
    ``ascii`` encodings; ``byte skip`` and ``line skip``. A fourth axis with
    no direction (``none``: time, or a list of frames) becomes the volume's
    frames. Key/value pairs and comments are never read: they are where a
    header keeps free text.
    """
    name = Path(path).name
    lines, data_offset = _header_lines(path)
    if not lines or not lines[0].startswith("NRRD000"):
        raise VolumeError(f"{name} is not a NRRD file (it does not start with NRRD000)")
    fields: Dict[str, str] = {}
    for line in lines[1:]:
        if line.startswith("#") or ":=" in line.split(": ", 1)[0]:
            continue                       # a comment or a key/value pair
        key, sep, value = line.partition(": ")
        if sep:
            fields[key.strip().lower()] = value.strip()
    try:
        dimension = int(fields["dimension"])
        sizes = [int(v) for v in fields["sizes"].split()]
        type_name = fields["type"].lower()
    except (KeyError, ValueError) as exc:
        raise VolumeError(f"{name}: the NRRD header lacks a readable dimension, sizes or "
                          f"type ({exc})") from exc
    if type_name not in _NRRD_TYPES:
        raise VolumeError(f"{name}: NRRD type {type_name!r} is not a number type Potato reads")
    if len(sizes) != dimension or dimension not in (3, 4) or min(sizes) < 1:
        raise VolumeError(f"{name}: a NRRD volume needs dimension 3 or 4 with a size for "
                          f"each axis; the header says {dimension} and {sizes}")
    _check_size(sizes, name)
    encoding = fields.get("encoding", "raw").lower()
    compression = {"raw": "", "gzip": "gzip", "gz": "gzip", "bzip2": "bzip2", "bz2": "bzip2",
                   "ascii": "ascii", "text": "ascii", "txt": "ascii"}.get(encoding)
    if compression is None:
        raise VolumeError(f"{name}: NRRD encoding {encoding!r} is not one Potato reads "
                          "(raw, gzip, bzip2, ascii)")
    dtype = np.dtype(_NRRD_TYPES[type_name])
    if dtype.itemsize > 1 and compression != "ascii":
        endian = fields.get("endian", "").lower()
        if endian not in ("little", "big"):
            raise VolumeError(f"{name}: the NRRD header does not say the byte order (endian)")
        dtype = dtype.newbyteorder("<" if endian == "little" else ">")

    space = fields.get("space", "").lower()
    if space and space not in _NRRD_SPACES:
        raise VolumeError(f"{name}: NRRD space {space!r} is not one Potato reads "
                          "(right-anterior-superior, left-anterior-superior, "
                          "left-posterior-superior)")
    flips = _NRRD_SPACES.get(space, _NRRD_SPACES["lps"])
    units = fields.get("space units", "")
    if units and any(u.strip('"') not in ("mm", "") for u in units.split()):
        raise VolumeError(f"{name}: NRRD space units {units} are not millimetres")
    if "space directions" in fields:
        directions = _vectors(fields["space directions"])
        if len(directions) != dimension or any(d is not None and len(d) != 3
                                               for d in directions):
            raise VolumeError(f"{name}: NRRD space directions do not give a 3-vector or "
                              "none for each axis")
        spatial = [axis for axis, d in enumerate(directions) if d is not None]
        vectors = np.array([directions[axis] for axis in spatial], dtype=float)
    else:
        try:
            spacings = [float(v) for v in fields.get("spacings", "").split()] or [1.0] * dimension
        except ValueError as exc:
            raise VolumeError(f"{name}: NRRD spacings are not numbers") from exc
        if len(spacings) != dimension:
            raise VolumeError(f"{name}: NRRD spacings do not give a value for each axis")
        spatial = [axis for axis, v in enumerate(spacings) if np.isfinite(v)]
        vectors = np.diag([spacings[axis] for axis in spatial]) if len(spatial) == 3 \
            else np.zeros((len(spatial), 3))
    origin_vectors = _vectors(fields.get("space origin", "(0,0,0)"))
    if len(origin_vectors) != 1 or origin_vectors[0] is None or len(origin_vectors[0]) != 3:
        raise VolumeError(f"{name}: NRRD space origin is not a 3-vector")
    origin = np.array(origin_vectors[0], dtype=float)

    data_file = fields.get("data file") or fields.get("datafile")
    if data_file:
        if data_file.upper().startswith("LIST") or len(data_file.split()) > 1:
            raise VolumeError(f"{name}: the NRRD data is split over several files; "
                              "save it as one .nrrd file first")
        source, offset = _data_file(path, data_file, "data file"), 0
    elif name.lower().endswith(".nhdr"):
        raise VolumeError(f"{name} is a detached NRRD header that names no data file")
    else:
        source, offset = path, data_offset
    try:
        line_skip = int(fields.get("line skip", fields.get("lineskip", 0)))
        byte_skip = int(fields.get("byte skip", fields.get("byteskip", 0)))
    except ValueError as exc:
        raise VolumeError(f"{name}: NRRD line skip or byte skip is not a whole number") from exc
    count = int(np.prod(sizes))
    if compression == "ascii":
        with open(source, "rb") as handle:
            handle.seek(offset)
            for _ in range(line_skip):
                handle.readline()
            text = handle.read().decode("latin-1").replace(",", " ").split()
        if len(text) < count:
            raise VolumeError(f"{name}: the file holds {len(text):,} values and the header "
                              f"describes {count:,}")
        try:
            flat = np.array(text[:count], dtype=np.float64)
        except ValueError as exc:
            raise VolumeError(f"{name}: the ASCII voxel data is not all numbers") from exc
    else:
        raw = _read_payload(source, -1 if byte_skip == -1 else offset, count * dtype.itemsize,
                            compression=compression, skip=max(byte_skip, 0),
                            line_skip=line_skip, name=name)
        flat = np.frombuffer(raw, dtype=dtype, count=count)
    # NRRD's first axis varies fastest: Fortran order over the sizes.
    array = flat.reshape(sizes, order="F")
    return _grid_volume(array, spatial, vectors, origin, flips, name)


def _read_metaimage(path: str) -> Volume:
    """A MetaImage file (.mha) or header (.mhd) and its data file.

    World coordinates are LPS, as ITK writes them. Reads ``TransformMatrix``
    (or ``Rotation``/``Orientation``; each run of NDims values is one axis's
    direction, as ITK reads it), ``ElementSpacing`` and ``Offset`` (or
    ``Origin``/``Position``); raw or zlib-compressed (``CompressedData``)
    data, either byte order, ``HeaderSize``. ``AnatomicalOrientation`` is
    ignored, as ITK ignores it. A fourth dimension becomes the frames.
    """
    name = Path(path).name

    def is_last(line: str) -> bool:
        return line.split("=", 1)[0].strip().lower() == "elementdatafile"

    lines, data_offset = _header_lines(path, last=is_last)
    fields: Dict[str, str] = {}
    for line in lines:
        key, sep, value = line.partition("=")
        if sep:
            fields[key.strip().lower()] = value.strip()
    if "elementdatafile" not in fields:
        raise VolumeError(f"{name} is not a MetaImage file (it has no ElementDataFile line)")
    if fields.get("objecttype", "Image").lower() != "image":
        raise VolumeError(f"{name}: MetaImage ObjectType {fields['objecttype']!r} is not Image")
    try:
        ndims = int(fields["ndims"])
        sizes = [int(v) for v in fields["dimsize"].split()]
        element = fields["elementtype"].upper()
    except (KeyError, ValueError) as exc:
        raise VolumeError(f"{name}: the MetaImage header lacks a readable NDims, DimSize or "
                          f"ElementType ({exc})") from exc
    if element not in _META_TYPES:
        raise VolumeError(f"{name}: MetaImage ElementType {element} is not a number type "
                          "Potato reads")
    if ndims not in (3, 4) or len(sizes) != ndims or min(sizes) < 1:
        raise VolumeError(f"{name}: a MetaImage volume needs NDims 3 or 4 with a DimSize for "
                          f"each; the header says {ndims} and {sizes}")
    if int(fields.get("elementnumberofchannels", 1) or 1) != 1:
        raise VolumeError(f"{name} has {fields['elementnumberofchannels']} values per voxel "
                          "(a colour or vector image); a volume has one")
    if str(fields.get("binarydata", "True")).lower() not in ("true", "1"):
        raise VolumeError(f"{name}: MetaImage with text (BinaryData = False) voxels is not read; "
                          "save it as binary")
    _check_size(sizes, name)

    def numbers(keys, count, default):
        for key in keys:
            if key in fields:
                try:
                    values = [float(v) for v in fields[key].split()]
                except ValueError as exc:
                    raise VolumeError(f"{name}: MetaImage {key} is not numbers") from exc
                if len(values) != count:
                    raise VolumeError(f"{name}: MetaImage {key} has {len(values)} values, "
                                      f"not {count}")
                return values
        return default

    spacing = numbers(("elementspacing", "elementsize"), ndims, [1.0] * ndims)
    offset = numbers(("offset", "origin", "position"), ndims, [0.0] * ndims)
    matrix = numbers(("transformmatrix", "rotation", "orientation"), ndims * ndims,
                     list(np.eye(ndims).ravel()))
    rows = np.array(matrix, dtype=float).reshape(ndims, ndims)[:3, :3]  # row n: axis n
    vectors = rows * np.array(spacing[:3], dtype=float)[:, None]
    msb = any(str(fields.get(key, "")).lower() == "true"
              for key in ("elementbyteordermsb", "binarydatabyteordermsb"))
    dtype = np.dtype(_META_TYPES[element]).newbyteorder(">" if msb else "<")
    compressed = str(fields.get("compresseddata", "False")).lower() == "true"
    data_name = fields["elementdatafile"]
    if data_name.upper() == "LOCAL":
        source, start = path, data_offset
    elif data_name.upper().startswith("LIST") or len(data_name.split()) > 1:
        raise VolumeError(f"{name}: the MetaImage data is split over several files; save it "
                          "as one .mha file first")
    else:
        source, start = _data_file(path, data_name, "ElementDataFile"), 0
    try:
        header_size = int(fields.get("headersize", 0) or 0)
    except ValueError as exc:
        raise VolumeError(f"{name}: MetaImage HeaderSize is not a whole number") from exc
    count = int(np.prod(sizes))
    if header_size == -1:
        start = -1
    elif header_size > 0:
        start += header_size
    raw = _read_payload(source, start, count * dtype.itemsize,
                        compression="gzip" if compressed else "", name=name)
    array = np.frombuffer(raw, dtype=dtype, count=count).reshape(sizes, order="F")
    return _grid_volume(array, [0, 1, 2], vectors, np.array(offset[:3], dtype=float),
                        _NRRD_SPACES["lps"], name)


def _read_dicom_series(directory: str) -> Volume:
    import nibabel as nib
    import pydicom

    files = []
    for name in sorted(os.listdir(directory)):
        full = os.path.join(directory, name)
        if not os.path.isfile(full) or name.startswith("."):
            continue
        try:
            ds = pydicom.dcmread(full, stop_before_pixels=True)
        except Exception:
            continue                    # not DICOM: a README, a thumbnail
        if "PixelData" not in ds and not hasattr(ds, "Rows"):
            continue
        files.append((full, ds))
    if not files:
        raise VolumeError(f"{Path(directory).name}/ holds no DICOM images")

    by_series: Dict[str, list] = {}
    for full, ds in files:
        by_series.setdefault(str(getattr(ds, "SeriesInstanceUID", "")), []).append((full, ds))
    if len(by_series) > 1:
        raise VolumeError(f"{Path(directory).name}/ holds {len(by_series)} DICOM series; "
                          "put each series in its own directory")
    series = next(iter(by_series.values()))
    first = series[0][1]
    multiframe = [item for item in series if int(getattr(item[1], "NumberOfFrames", 1) or 1) > 1]
    if multiframe and (len(multiframe) > 1 or len(series) > 1):
        raise VolumeError("this series mixes several multi-frame files, or multi-frame and "
                          "single-frame files; put one multi-frame file in its own directory")
    _check_size((int(getattr(first, "Rows", 0) or 0), int(getattr(first, "Columns", 0) or 0),
                 int(getattr(multiframe[0][1], "NumberOfFrames", 1) or 1) if multiframe
                 else len(series)), f"{Path(directory).name}/")
    frames = _enhanced_frames(*multiframe[0]) if multiframe else [_classic_frame(f, ds)
                                                                  for f, ds in series]
    for key, attr in (("orientation", "ImageOrientationPatient"),
                      ("position", "ImagePositionPatient"), ("spacing", "PixelSpacing")):
        if any(frame[key] is None for frame in frames):
            raise VolumeError(f"the DICOM images have no {attr}, so they cannot be "
                              "placed in 3D")
    if any(str(getattr(ds, "BurnedInAnnotation", "")).upper() == "YES" for _f, ds in series):
        # Ultrasound and secondary captures often write the patient's name
        # into the image itself, where no tag filter can reach it.
        raise VolumeError("these images are marked BurnedInAnnotation YES: patient "
                          "details may be written into the pixels. Remove them from "
                          "the images before using the series")

    orientation = np.array(frames[0]["orientation"], dtype=float)
    for frame in frames:
        if not np.allclose(np.array(frame["orientation"], dtype=float), orientation, atol=1e-4):
            raise VolumeError("the slices do not all have the same orientation "
                              "(ImageOrientationPatient); a localizer or scout image "
                              "may be in the series. Remove it and try again")
    row_dir, col_dir = orientation[:3], orientation[3:]
    normal = np.cross(row_dir, col_dir)
    frames.sort(key=lambda frame: float(np.dot(np.array(frame["position"], dtype=float), normal)))
    positions = [np.array(frame["position"], dtype=float) for frame in frames]
    if len(frames) > 1:
        steps = np.diff([float(np.dot(p, normal)) for p in positions])
        if np.any(steps <= 0) or np.ptp(steps) > 0.01 * max(abs(steps.mean()), 1e-6):
            raise VolumeError("the DICOM slices are not evenly spaced along one axis "
                              "(missing or duplicated slices?)")
        slice_vector = (positions[-1] - positions[0]) / (len(frames) - 1)
        cosine = abs(float(np.dot(slice_vector, normal))) / max(np.linalg.norm(slice_vector), 1e-9)
        tilt = float(np.degrees(np.arccos(min(1.0, cosine))))
        if tilt > 0.5:
            # The world geometry would be right (a sheared affine) but the
            # views and the slice spacing would not.
            raise VolumeError(f"the series has a {tilt:.1f} degree gantry tilt; resample "
                              "it to orthogonal slices first (dcm2niix does this)")
    else:
        slice_vector = normal * float(frames[0]["thickness"] or 1.0)

    if multiframe:
        pixels_all = decode_pixels(multiframe[0][0])
        if pixels_all.ndim == 2:
            pixels_all = pixels_all[None]
        slices = [pixels_all[frame["frame"]].astype(np.float32) * frame["slope"] + frame["intercept"]
                  for frame in frames]
    else:
        slices = []
        for frame in frames:
            pixels = decode_pixels(frame["file"]).astype(np.float32)
            slices.append(pixels * frame["slope"] + frame["intercept"])
    stack = np.stack(slices, axis=0)                      # (slice, row, col)
    data_ijk = np.ascontiguousarray(stack.transpose(2, 1, 0))  # (col, row, slice)

    row_spacing, col_spacing = (float(v) for v in frames[0]["spacing"])
    lps = np.eye(4)
    lps[:3, 0] = row_dir * col_spacing                    # i: along a row
    lps[:3, 1] = col_dir * row_spacing                    # j: down a column
    lps[:3, 2] = slice_vector
    lps[:3, 3] = positions[0]
    ras = np.diag([-1.0, -1.0, 1.0, 1.0]) @ lps

    windows = []
    centers, widths = frames[0]["window"]
    if centers is not None and widths is not None:
        centers = list(centers) if hasattr(centers, "__iter__") else [centers]
        widths = list(widths) if hasattr(widths, "__iter__") else [widths]
        windows = [(float(c), float(w)) for c, w in zip(centers, widths)]

    volume = _canonical(nib.Nifti1Image(data_ijk, ras), "dicom",
                        modality=str(getattr(first, "Modality", "") or ""),
                        dicom_windows=windows, header=first)
    # Source order: source voxel k is dicom_files[k] (to_source_order maps a
    # canonical mask back onto it), or frame dicom_frames[k] of the one
    # multi-frame file.
    if multiframe:
        volume.dicom_files = [multiframe[0][0]]
        volume.dicom_frames = [frame["frame"] for frame in frames]
    else:
        volume.dicom_files = [frame["file"] for frame in frames]
    return volume


#: What to install, or do, when a compressed DICOM cannot be decoded.
DECODER_HINT = ("pip install 'potato-annotation[volumes]' installs GDCM (python-gdcm), which "
                "decodes JPEG, JPEG Lossless, JPEG-LS, JPEG 2000 and RLE; or convert the "
                "files to an uncompressed transfer syntax first (gdcmconv --raw)")


def decode_pixels(path: str) -> np.ndarray:
    """A DICOM file's decoded pixel array, or a VolumeError that names the
    transfer syntax and, when no installed decoder reads it, what to install.
    pydicom decodes compressed pixels through optional plugins, so a series
    straight from a PACS (often JPEG Lossless) can fail to decode where an
    uncompressed one reads."""
    import pydicom
    name = Path(path).name
    try:
        ds = pydicom.dcmread(path)
    except Exception as exc:
        raise VolumeError(f"{name} could not be read as DICOM: {exc}") from exc
    try:
        return ds.pixel_array
    except Exception as exc:
        raise VolumeError(decode_failure(ds, name, exc)) from exc


def decode_failure(ds, name: str, exc: Exception) -> str:
    """Why ``ds``'s pixels did not decode, as a message for the page."""
    syntax = getattr(getattr(ds, "file_meta", None), "TransferSyntaxUID", None)
    if syntax is None:
        return f"{name}'s pixels could not be decoded: {exc}"
    label = f"{getattr(syntax, 'name', '') or 'unknown'} ({syntax})"
    if _no_decoder(syntax, exc):
        return (f"{name}'s pixels are compressed as {label}, and no installed decoder reads "
                f"it: {DECODER_HINT}")
    return f"{name}'s pixels ({label}) could not be decoded: {exc}"


def _no_decoder(syntax, exc: Exception) -> bool:
    """True when the failure is a missing decoder rather than a damaged file."""
    try:
        from pydicom.pixels import get_decoder
        decoder = get_decoder(syntax)
        return not decoder.is_available
    except NotImplementedError:
        return True                     # a transfer syntax pydicom has no decoder for
    except Exception:
        text = str(exc).lower()          # pydicom 2.x: no pixels.get_decoder
        return any(word in text for word in ("missing", "not installed", "no available",
                                             "unavailable", "handler"))


def _classic_frame(path: str, ds) -> Dict[str, Any]:
    """One single-frame DICOM file as a frame record."""
    return {"file": path, "frame": None,
            "orientation": getattr(ds, "ImageOrientationPatient", None),
            "position": getattr(ds, "ImagePositionPatient", None),
            "spacing": getattr(ds, "PixelSpacing", None),
            "thickness": getattr(ds, "SliceThickness", None),
            "slope": float(getattr(ds, "RescaleSlope", 1) or 1),
            "intercept": float(getattr(ds, "RescaleIntercept", 0) or 0),
            "window": (getattr(ds, "WindowCenter", None), getattr(ds, "WindowWidth", None))}


def _enhanced_frames(path: str, ds) -> List[Dict[str, Any]]:
    """Each frame of a multi-frame (enhanced) DICOM file as a frame record.

    Enhanced files keep each frame's geometry in its own functional groups
    (PerFrameFunctionalGroupsSequence), with what all frames share in
    SharedFunctionalGroupsSequence; a value per frame wins over a shared one,
    and a shared one over the same attribute at the top level.
    """
    shared_seq = getattr(ds, "SharedFunctionalGroupsSequence", None)
    shared = shared_seq[0] if shared_seq else None
    per_frame = list(getattr(ds, "PerFrameFunctionalGroupsSequence", None) or [])
    count = int(getattr(ds, "NumberOfFrames", 1) or 1)
    if len(per_frame) != count:
        raise VolumeError(f"{Path(path).name} has {count} frames but "
                          f"{len(per_frame)} per-frame functional groups")

    def value(group, sequence, attr):
        for owner in (group, shared):
            items = getattr(owner, sequence, None) if owner is not None else None
            if items:
                found = getattr(items[0], attr, None)
                if found is not None:
                    return found
        # Some vendor and legacy-converted files leave a value (RescaleSlope,
        # WindowCenter) at the top level instead of in a functional group.
        return getattr(ds, attr, None)

    frames = []
    for index, group in enumerate(per_frame):
        slope = value(group, "PixelValueTransformationSequence", "RescaleSlope")
        intercept = value(group, "PixelValueTransformationSequence", "RescaleIntercept")
        frames.append({
            "file": path, "frame": index,
            "orientation": value(group, "PlaneOrientationSequence", "ImageOrientationPatient"),
            "position": value(group, "PlanePositionSequence", "ImagePositionPatient"),
            "spacing": value(group, "PixelMeasuresSequence", "PixelSpacing"),
            "thickness": value(group, "PixelMeasuresSequence", "SliceThickness"),
            "slope": float(slope if slope is not None else 1) or 1.0,
            "intercept": float(intercept if intercept is not None else 0),
            "window": (value(group, "FrameVOILUTSequence", "WindowCenter"),
                       value(group, "FrameVOILUTSequence", "WindowWidth")),
        })
    return frames


def to_source_order(volume: "Volume", array: np.ndarray) -> np.ndarray:
    """A canonical [i, j, k] array in the source file's voxel order.

    For a DICOM series that is [column, row, slice] with slice k in
    ``volume.dicom_files[k]``; for NIfTI, the file's own axes.
    """
    from nibabel.orientations import apply_orientation, ornt_transform
    canonical_ornt = np.array([[0, 1], [1, 1], [2, 1]])
    return apply_orientation(array, ornt_transform(canonical_ornt, volume.source_ornt))


def from_source_order(volume: "Volume", array: np.ndarray) -> np.ndarray:
    """The inverse of to_source_order: an array in the source file's voxel
    order (for DICOM, [column, row, slice]) in canonical [i, j, k] order."""
    from nibabel.orientations import apply_orientation, ornt_transform
    canonical_ornt = np.array([[0, 1], [1, 1], [2, 1]])
    return apply_orientation(array, ornt_transform(volume.source_ornt, canonical_ornt))


# -- caching ---------------------------------------------------------------

_cache: "OrderedDict[Tuple[str, float], Volume]" = OrderedDict()
_cache_lock = threading.Lock()
_CACHE_SIZE = 3


def _version(path: str) -> float:
    if os.path.isdir(path):
        stamps = [os.path.getmtime(os.path.join(path, n)) for n in os.listdir(path)]
        return max(stamps + [os.path.getmtime(path)])
    return os.path.getmtime(path)


def open_item_volume(config: Dict[str, Any], path: str) -> Volume:
    """The volume an item names: a path in the media directory, or a
    ``dicomweb://`` series (fetched once into the server's cache)."""
    from potato.media import dicomweb
    if dicomweb.is_ref(path):
        try:
            return load_volume(str(dicomweb.fetch_series(config, path)))
        except dicomweb.DicomWebError as exc:
            raise VolumeError(str(exc)) from None
    from potato.media.paths import resolve_media_path
    _root, resolved = resolve_media_path(config, path, context="Volume")
    if resolved is None or not os.path.exists(resolved):
        raise VolumeError(f"volume {path} not found in the media directory")
    return load_volume(resolved)


def load_volume(path: str) -> Volume:
    """read_volume with a small in-process cache keyed by path and mtime."""
    key = (os.path.abspath(path), _version(path))
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    volume = read_volume(path)
    with _cache_lock:
        _cache[key] = volume
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
    return volume


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


# -- views -----------------------------------------------------------------

def view_slice(volume: Volume, axis: str, index: int) -> np.ndarray:
    """The 2D array an axis view shows at ``index``, in screen orientation."""
    data = volume.data
    ni, nj, nk = volume.shape
    if axis == "axial":
        if not 0 <= index < nk:
            raise VolumeError(f"axial slice {index} is outside 0..{nk - 1}")
        return data[::-1, ::-1, index].T
    if axis == "coronal":
        if not 0 <= index < nj:
            raise VolumeError(f"coronal slice {index} is outside 0..{nj - 1}")
        return data[::-1, index, ::-1].T
    if axis == "sagittal":
        if not 0 <= index < ni:
            raise VolumeError(f"sagittal slice {index} is outside 0..{ni - 1}")
        return data[index, ::-1, ::-1].T
    raise VolumeError(f"axis must be one of {', '.join(AXES)}")


def windows(volume: Volume) -> List[Dict[str, Any]]:
    """Window presets to offer: the file's own, the modality's, a fallback.

    Computed once per loaded volume: the slice route asks for the default on
    every request, and the percentiles read the whole array."""
    cached = getattr(volume, "_windows", None)
    if cached is None:
        cached = _windows(volume)
        object.__setattr__(volume, "_windows", cached)
    return [dict(w) for w in cached]


def _windows(volume: Volume) -> List[Dict[str, Any]]:
    out = [{"name": f"From file{'' if i == 0 else f' {i + 1}'}", "center": c, "width": w}
           for i, (c, w) in enumerate(volume.dicom_windows) if w > 0]
    out += [{"name": n, "center": c, "width": w}
            for n, c, w in PRESETS.get(volume.modality.upper(), [])]
    finite = volume.data[np.isfinite(volume.data)]
    lo, hi = np.percentile(finite, [1, 99])
    out.append({"name": "Auto", "center": float((lo + hi) / 2),
                "width": float(max(hi - lo, 1e-6))})
    if volume.modality.upper() != "CT":
        for name, low, high in PERCENTILE_PRESETS:
            lo, hi = np.percentile(finite, [low, high])
            out.append({"name": name, "center": float((lo + hi) / 2),
                        "width": float(max(hi - lo, 1e-6))})
    return out


def render_png(volume: Volume, axis: str, index: int, center: float, width: float) -> bytes:
    return render_plane_png(view_slice(volume, axis, index).astype(np.float32), center, width)


def header_tags(volume: Volume, display_tags: Sequence[str],
                allow_identifying_tags: Sequence[str] = ()) -> Dict[str, str]:
    """The header values an annotator may see, in the order asked for."""
    if volume.header is None:
        return {}
    allowed = set(allow_identifying_tags or ())
    shown = {}
    for keyword in display_tags or ():
        if keyword in IDENTIFYING_TAGS and keyword not in allowed:
            continue
        value = volume.header.get(keyword)
        if value is None:
            value = _shared_functional_value(volume.header, keyword)
        if value is None:
            continue
        text = str(value.value if hasattr(value, "value") else value)
        if text:
            shown[keyword] = text
    return shown


def _shared_functional_value(header, keyword: str):
    """A tag an enhanced file keeps in its shared functional groups
    (SliceThickness under PixelMeasuresSequence, say), or None."""
    shared = getattr(header, "SharedFunctionalGroupsSequence", None)
    if not shared:
        return None
    for element in shared[0]:
        if element.VR == "SQ" and element.value:
            found = element.value[0].get(keyword)
            if found is not None:
                return found
    return None


def raw_slice(volume: Volume, axis: str, index: int) -> Tuple[bytes, str]:
    """A view's slice as little-endian values in screen orientation, row by
    row, for the viewer's intensity readout and intensity-limited brush.

    ``("i2", bytes)`` when every value in the volume is a whole number that
    fits in int16 (CT in HU, most MR), else ``("f4", bytes)``. The values are
    the same pixels the PNG shows, before the window.
    """
    plane = view_slice(volume, axis, index)
    dtype = _raw_dtype(volume)
    return np.ascontiguousarray(plane, dtype=np.dtype(dtype).newbyteorder("<")).tobytes(), dtype


def _raw_dtype(volume: Volume) -> str:
    cached = getattr(volume, "_raw_dtype", None)
    if cached is None:
        data = volume.data
        finite = np.isfinite(data).all()
        whole = finite and bool(np.all(np.equal(np.mod(data, 1), 0)))
        fits = whole and data.size and -32768 <= float(data.min()) and float(data.max()) <= 32767
        cached = "i2" if fits else "f4"
        object.__setattr__(volume, "_raw_dtype", cached)
    return cached


#: The most voxels the browser's 3D engine is sent. A float32 volume of this
#: size is 256 MB on the wire before gzip and in GPU memory after.
MAX_ENGINE_VOXELS = 64_000_000


def engine_nifti(volume: Volume) -> bytes:
    """engine_nifti, built once per loaded volume: every annotator opening an
    item asks for the same file, and building it copies the volume twice and
    compresses it. Kept on the volume, so it goes when load_volume's cache
    lets the volume go."""
    count = int(np.prod(volume.shape))
    if count > MAX_ENGINE_VOXELS:
        raise VolumeError(f"the volume has {count:,} voxels, more than the 3D view's "
                          f"{MAX_ENGINE_VOXELS:,}; the slice views still work")
    cached = getattr(volume, "_engine_nifti", None)
    if cached is None:
        cached = _engine_nifti(volume)
        object.__setattr__(volume, "_engine_nifti", cached)
    return cached


def _engine_nifti(volume: Volume) -> bytes:
    """The volume as .nii.gz bytes in canonical order, for the 3D engine.

    A fresh header: the voxels, the canonical affine, nothing else from the
    file (a NIfTI's free-text fields and a DICOM's tags stay on the server).
    int16 when the values allow (see raw_slice), else float32.
    """
    import gzip
    import nibabel as nib
    dtype = np.int16 if _raw_dtype(volume) == "i2" else np.float32
    image = nib.Nifti1Image(np.asarray(volume.data, dtype=dtype), volume.affine)
    image.header.set_xyzt_units("mm")
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0, compresslevel=4) as gz:
        gz.write(image.to_bytes())
    return buffer.getvalue()


def describe(volume: Volume, display_tags=(), allow_identifying_tags=()) -> Dict[str, Any]:
    finite = volume.data[np.isfinite(volume.data)]
    return {
        "kind": volume.kind,
        "shape": list(volume.shape),
        "spacing": [round(s, 6) for s in volume.spacing],
        # Canonical voxel (i, j, k, 1) -> RAS mm: the viewer's mm readout and
        # ruler lengths, and the grid check between sequences of one item.
        "affine": [[round(float(v), 6) for v in row] for row in volume.affine],
        "modality": volume.modality,
        "range": [float(finite.min()), float(finite.max())] if finite.size else [0, 0],
        "windows": windows(volume),
        "tags": header_tags(volume, display_tags, allow_identifying_tags),
        "frames": volume.frame_count,
        # The oblique view's plane: cells per side and cell size in mm (the
        # browser turns cells into voxels with these; see "oblique slices").
        "oblique": dict(zip(("cells", "step"), oblique_geometry(volume))),
    }


# -- oblique slices ----------------------------------------------------------
#
# An oblique view is a plane through the volume at any angle. Its geometry is
# shared with volume-annotation.js (``_obliqueBasis``), which turns a screen
# cell into the voxel this function sampled there; change both together.
#
# Work in "grid millimetres": voxel index times spacing, along the canonical
# axes (i toward Right, j toward Anterior, k toward Superior). At zero tilt
# the plane is axial and drawn like the axial view: a column step is
# a0 = (-1, 0, 0) (toward the patient's left) and a row step is
# b0 = (0, -1, 0) (toward posterior). The tilts rotate both, first by
# ``tilt_i`` degrees about the i axis, then ``tilt_j`` degrees about the j
# axis: R = Ry(tilt_j) @ Rx(tilt_i). The plane's normal n = a x b is +k at
# zero tilt, and ``offset`` moves the plane that many millimetres along it.
#
# The plane is N x N cells of s mm, s the smallest voxel spacing and N enough
# cells to cover the volume's diagonal (at most OBLIQUE_MAX_CELLS), centred on
# ``center`` (a voxel, fractional allowed):
#
#   point(c, r) = center*spacing + offset*n + (c - h)*s*a + (r - h)*s*b,  h = (N-1)/2
#   voxel(c, r) = point(c, r) / spacing

#: The widest an oblique plane is drawn, in cells.
OBLIQUE_MAX_CELLS = 768


def oblique_basis(tilt_i: float, tilt_j: float):
    """(a, b, n): the column step, row step and normal, unit vectors in grid
    millimetres, for tilts in degrees."""
    x, y = np.radians(float(tilt_i)), np.radians(float(tilt_j))
    rx = np.array([[1, 0, 0], [0, np.cos(x), -np.sin(x)], [0, np.sin(x), np.cos(x)]])
    ry = np.array([[np.cos(y), 0, np.sin(y)], [0, 1, 0], [-np.sin(y), 0, np.cos(y)]])
    rotation = ry @ rx
    a = rotation @ np.array([-1.0, 0.0, 0.0])
    b = rotation @ np.array([0.0, -1.0, 0.0])
    return a, b, np.cross(a, b)


def oblique_geometry(volume: Volume) -> Tuple[int, float]:
    """(N, s): cells per side and cell size in mm of every oblique plane."""
    spacing = np.asarray(volume.spacing, dtype=float)
    step = float(spacing.min())
    diagonal = float(np.linalg.norm(np.asarray(volume.shape) * spacing))
    return int(min(OBLIQUE_MAX_CELLS, max(2, np.ceil(diagonal / step)))), step


def oblique_voxels(volume: Volume, center: Sequence[float], tilt_i: float, tilt_j: float,
                   offset: float = 0.0) -> np.ndarray:
    """The fractional voxel (i, j, k) of every cell: shape (N, N, 3), [row, col]."""
    size, step = oblique_geometry(volume)
    spacing = np.asarray(volume.spacing, dtype=float)
    a, b, n = oblique_basis(tilt_i, tilt_j)
    origin = np.asarray(center, dtype=float) * spacing + float(offset) * n
    h = (size - 1) / 2.0
    cols = (np.arange(size) - h) * step
    rows = (np.arange(size) - h) * step
    points = (origin[None, None, :] + cols[None, :, None] * a[None, None, :]
              + rows[:, None, None] * b[None, None, :])
    return points / spacing


def oblique_slice(volume: Volume, center: Sequence[float], tilt_i: float, tilt_j: float,
                  offset: float = 0.0) -> np.ndarray:
    """The oblique plane's values, linearly interpolated, NaN outside the volume."""
    from scipy.ndimage import map_coordinates
    voxels = oblique_voxels(volume, center, tilt_i, tilt_j, offset)
    coords = voxels.reshape(-1, 3).T
    values = map_coordinates(np.asarray(volume.data, dtype=np.float32), coords, order=1,
                             mode="constant", cval=np.nan)
    size = voxels.shape[0]
    shape = np.asarray(volume.shape)[:, None]
    outside = np.any((coords < -0.5) | (coords > shape - 0.5), axis=0)
    values[outside] = np.nan
    return values.reshape(size, size)


def render_plane_png(plane: np.ndarray, center: float, width: float) -> bytes:
    """A windowed 8-bit PNG of a 2D array; NaN (outside the volume) is black."""
    from PIL import Image
    width = max(float(width), 1e-6)
    low = center - width / 2
    scaled = np.clip((np.nan_to_num(plane, nan=low) - low) / width, 0, 1) * 255
    image = Image.fromarray(scaled.astype(np.uint8), mode="L")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=False)
    return buffer.getvalue()
