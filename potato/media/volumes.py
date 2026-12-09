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
VOLUME_FILE_SUFFIXES = NIFTI_SUFFIXES + MGH_SUFFIXES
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
    """A DICOM or NIfTI file, which /media/ must not hand out as-is.

    DICOM is recognised by its "DICM" preamble marker at byte 128, so a
    file without a .dcm suffix is caught too; NIfTI by suffix or by its
    single-file magic. Both carry header text (patient tags, or NIfTI's free
    descrip / aux_file / db_name fields) that the volume routes filter.
    """
    lowered = str(path).lower()
    if lowered.endswith(VOLUME_FILE_SUFFIXES + (".hdr",)):
        return True
    try:
        with open(path, "rb") as handle:
            head = handle.read(352)
    except OSError:
        return False
    if len(head) >= 132 and head[128:132] == b"DICM":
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
    """Read a NIfTI file or a directory holding one DICOM series. A NIfTI
    file needs only nibabel: a training host with no pydicom reads NIfTI
    volumes all the same."""
    if os.path.isdir(path):
        _require()
        return _read_dicom_series(path)
    if str(path).lower().endswith(VOLUME_FILE_SUFFIXES):
        try:
            import nibabel  # noqa: F401
        except ImportError as exc:
            raise VolumeError(INSTALL_HINT) from exc
        return _read_nifti(path)
    raise VolumeError(f"{Path(path).name} is not a NIfTI file (.nii, .nii.gz), a FreeSurfer "
                      "volume (.mgz, .mgh) or a directory of DICOM files")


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
    """A NIfTI or MGH/MGZ file. MGH headers are not NIfTI headers, so only the
    affine is carried over; nothing else in them is shown or exported."""
    import nibabel as nib
    mgh = str(path).lower().endswith(MGH_SUFFIXES)
    try:
        image = nib.load(path)
    except Exception as exc:
        kind = "a FreeSurfer volume" if mgh else "NIfTI"
        raise VolumeError(f"{Path(path).name} could not be read as {kind}: {exc}") from exc
    _check_size(image.shape, Path(path).name)
    image = nib.Nifti1Image(np.asanyarray(image.dataobj).astype(np.float32),
                            image.affine, None if mgh else image.header)
    return _canonical(image, "nifti")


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
        pixels_all = pydicom.dcmread(multiframe[0][0]).pixel_array
        slices = [pixels_all[frame["frame"]].astype(np.float32) * frame["slope"] + frame["intercept"]
                  for frame in frames]
    else:
        slices = []
        for frame in frames:
            pixels = pydicom.dcmread(frame["file"]).pixel_array.astype(np.float32)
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
