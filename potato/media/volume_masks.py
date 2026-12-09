"""
Label masks on a 3D volume: storage, interpolation, import, export, agreement.

A volume annotation stores, per label, one binary mask per axial slice it
touches, in canonical voxel space (see volumes.py):

    {"labels": ["Lesion", "Bone"],
     "masks": {"Lesion": {"24": [counts...], "25": [...]}},
     "shapes": [...]}

Each slice mask is an array of shape (nJ, nI) -- row j, column i, voxel order
rather than screen order -- flattened row-major and run-length encoded as
alternating counts of 0s and 1s, starting with 0s (COCO's uncompressed RLE
over a C-order flatten). Masks painted on coronal or sagittal views are
written into the axial slices they cross, so this is the only stored form.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

logger = logging.getLogger(__name__)


# -- run-length encoding ----------------------------------------------------

def rle_encode(mask: np.ndarray) -> List[int]:
    flat = np.asarray(mask, dtype=bool).ravel(order="C")
    if flat.size == 0:
        return []
    changes = np.flatnonzero(np.diff(flat.astype(np.int8))) + 1
    bounds = np.concatenate(([0], changes, [flat.size]))
    counts = np.diff(bounds).tolist()
    if flat[0]:
        counts = [0] + counts
    return [int(c) for c in counts]


def rle_decode(counts: Sequence[int], shape: Tuple[int, int]) -> np.ndarray:
    total = int(shape[0]) * int(shape[1])
    flat = np.zeros(total, dtype=bool)
    position, value = 0, False
    for count in counts or ():
        count = int(count)
        if count < 0 or position + count > total:
            raise ValueError("RLE runs past the end of the slice")
        if value:
            flat[position:position + count] = True
        position += count
        value = not value
    return flat.reshape(shape)


def slice_shape(volume_shape: Sequence[int]) -> Tuple[int, int]:
    ni, nj, _nk = volume_shape
    return int(nj), int(ni)


def check_shape(volume_shape: Sequence[int]) -> Tuple[int, int, int]:
    """A stored answer's ``shape`` as three positive ints, refused when it is
    larger than any volume Potato reads (volumes.MAX_VOXELS). The shape comes
    from the browser; trusted, one answer could make every reader of it
    allocate tens of gigabytes."""
    from potato.media.volumes import MAX_VOXELS
    try:
        ni, nj, nk = (int(n) for n in volume_shape)
    except (TypeError, ValueError):
        raise ValueError(f"shape {volume_shape!r} is not three whole numbers") from None
    if min(ni, nj, nk) < 1 or ni * nj * nk > MAX_VOXELS:
        raise ValueError(f"shape {[ni, nj, nk]} is outside what a volume can be")
    return ni, nj, nk


def label_volume(annotation: Dict[str, Any], volume_shape: Sequence[int],
                 label: str) -> np.ndarray:
    """One label's mask as a boolean [i, j, k] array."""
    ni, nj, nk = check_shape(volume_shape)
    out = np.zeros((ni, nj, nk), dtype=bool)
    for key, counts in ((annotation.get("masks") or {}).get(label) or {}).items():
        k = int(key)
        if 0 <= k < nk:
            out[:, :, k] = rle_decode(counts, (nj, ni)).T
    return out


def labelmap(annotation: Dict[str, Any], volume_shape: Sequence[int],
             labels: Optional[Sequence[str]] = None,
             values: Optional[Dict[str, int]] = None) -> np.ndarray:
    """All labels as one integer [i, j, k] array, 0 for background.

    Without ``values`` label n is ``labels[n-1]`` (uint8; the training path
    wants class indices). With ``values`` (``{name: value}``, see
    volume_annotation.label_values) each label is written as its value, uint8
    when every value fits and uint16 otherwise. Where labels overlap, the
    later label in the list wins.
    """
    labels = list(labels if labels is not None else annotation.get("labels") or [])
    numbers = ([int(values[label]) for label in labels] if values is not None
               else list(range(1, len(labels) + 1)))
    dtype = np.uint8 if max(numbers, default=0) <= 255 else np.uint16
    out = np.zeros(check_shape(volume_shape), dtype=dtype)
    for number, label in zip(numbers, labels):
        out[label_volume(annotation, volume_shape, label)] = number
    return out


#: How far a label map's affine may differ from its image's, in mm, before
#: the two are taken to be on different grids.
GRID_TOLERANCE_MM = 1e-3


def grid_problem(labels_volume, volume) -> Optional[str]:
    """Why a label map cannot be laid on ``volume`` voxel for voxel, or None.

    Both are canonical (volumes.read_volume), so matching shapes and affines
    mean voxel (i, j, k) is the same point in both. A FreeSurfer label map in
    its 256-cubed ``conformed`` space does not match the native T1 it came
    from; nothing is resampled here, because nearest-neighbour resampling of
    a label map moves boundaries the annotator would then be asked to trust.
    """
    frames = getattr(labels_volume, "frame_count", 1)
    if frames > 1:
        return (f"the label map has {frames} frames; a label map is one 3D volume. "
                f"Save the frame you mean as its own file")
    if tuple(labels_volume.shape) != tuple(volume.shape):
        return (f"the label map's grid is {list(labels_volume.shape)} and the image's is "
                f"{list(volume.shape)}. Resample the label map onto the image first "
                f"(mri_vol2vol --regheader --interp nearest, or antsApplyTransforms "
                f"-n NearestNeighbor)")
    corners = np.array([[0, 0, 0, 1], [volume.shape[0] - 1, volume.shape[1] - 1,
                                       volume.shape[2] - 1, 1]], dtype=float).T
    drift = np.abs(np.asarray(labels_volume.affine) @ corners
                   - np.asarray(volume.affine) @ corners)[:3].max()
    if drift > GRID_TOLERANCE_MM:
        return (f"the label map and the image have the same shape but sit {drift:.3g} mm "
                f"apart (their affines differ). Resample the label map onto the image first")
    return None


def labelmap_masks(labels_volume, volume, values: Dict[str, int]) -> Tuple[
        Dict[str, np.ndarray], List[int]]:
    """``({label: [i, j, k] mask}, values with no label)`` from a label map.

    ``values`` is ``{name: value}``. Values found in the map that no label
    has are returned so the page can say they were not loaded.
    """
    problem = grid_problem(labels_volume, volume)
    if problem:
        raise ValueError(problem)
    data = np.rint(np.asarray(labels_volume.data)).astype(np.int64)
    present = {int(v) for v in np.unique(data)} - {0}
    by_value = {int(v): name for name, v in values.items()}
    masks = {by_value[v]: data == v for v in sorted(present) if v in by_value}
    return masks, sorted(present - set(by_value))


def masks_from_volume(mask: np.ndarray) -> Dict[str, List[int]]:
    """A boolean [i, j, k] mask as the stored {k: counts} form (empty slices skipped)."""
    out = {}
    for k in range(mask.shape[2]):
        plane = mask[:, :, k].T
        if plane.any():
            out[str(k)] = rle_encode(plane)
    return out


# -- interpolation ---------------------------------------------------------

def _signed_distance(mask: np.ndarray) -> np.ndarray:
    from scipy.ndimage import distance_transform_edt
    if not mask.any():
        return np.full(mask.shape, np.inf)
    outside = distance_transform_edt(~mask)
    inside = distance_transform_edt(mask)
    return outside - inside


#: An interpolated slice smaller than this share of the smaller painted end
#: is a sliver, not a shape. Blending two outlines that do not overlap
#: shrinks each toward a point before the gap empties, and the last few
#: pixels of that shrinking would otherwise be filled in as if real.
MIN_SLIVER_FRACTION = 0.1


def interpolate_slices(slices: Dict[int, np.ndarray],
                       min_area_fraction: float = MIN_SLIVER_FRACTION) -> Dict[int, np.ndarray]:
    """Fill the gaps between painted slices of one label.

    Shape-based interpolation: each pair of consecutive painted slices with
    unpainted slices between them is blended through their signed distance
    maps. Returns only the new slices; painted ones are never changed, and
    the run before the first and after the last painted slice stays empty.
    A blended slice under ``min_area_fraction`` of the smaller end's area is
    left out, so interpolation_gaps reports it as empty.
    """
    painted = sorted(k for k, m in slices.items() if np.asarray(m).any())
    filled: Dict[int, np.ndarray] = {}
    for low, high in zip(painted, painted[1:]):
        if high - low < 2:
            continue
        mask_low = np.asarray(slices[low], dtype=bool)
        mask_high = np.asarray(slices[high], dtype=bool)
        floor = min_area_fraction * min(int(mask_low.sum()), int(mask_high.sum()))
        a, b = _signed_distance(mask_low), _signed_distance(mask_high)
        for k in range(low + 1, high):
            if k in slices and np.asarray(slices[k]).any():
                continue
            t = (k - low) / (high - low)
            blended = ((1 - t) * a + t * b) <= 0
            if blended.any() and blended.sum() >= floor:
                filled[k] = blended
    return filled


def interpolation_gaps(slices: Dict[int, np.ndarray],
                       filled: Dict[int, np.ndarray]) -> List[Dict[str, Any]]:
    """Gaps interpolation could not fill, for telling the annotator why.

    Blending two outlines that do not overlap shrinks each toward nothing
    before the other grows, so the middle slices come out empty. Each
    returned gap names the painted pair and the slices left empty.
    """
    painted = sorted(k for k, m in slices.items() if np.asarray(m).any())
    gaps = []
    for low, high in zip(painted, painted[1:]):
        empty = [k for k in range(low + 1, high)
                 if not (k in filled and np.asarray(filled[k]).any())
                 and not (k in slices and np.asarray(slices[k]).any())]
        if empty:
            gaps.append({"from": low, "to": high, "empty": empty})
    return gaps


# -- RTSTRUCT import -------------------------------------------------------

def rtstruct_masks(rtstruct_path: str, volume) -> Dict[str, np.ndarray]:
    """Each ROI of an RTSTRUCT as a boolean [i, j, k] mask on ``volume``.

    Contour points are patient coordinates (LPS); they are taken into the
    volume's canonical voxel space through its affine and filled per slice.
    Contours on planes that do not fall on a slice are dropped with a
    warning rather than smeared onto the nearest one.
    """
    import pydicom
    from PIL import Image, ImageDraw

    ds = pydicom.dcmread(rtstruct_path)
    names = {int(r.ROINumber): str(r.ROIName) for r in getattr(ds, "StructureSetROISequence", [])}
    to_voxel = np.linalg.inv(volume.affine)
    ni, nj, nk = volume.shape
    out: Dict[str, np.ndarray] = {}
    for roi in getattr(ds, "ROIContourSequence", []):
        name = names.get(int(roi.ReferencedROINumber), f"ROI {roi.ReferencedROINumber}")
        mask = out.setdefault(name, np.zeros((ni, nj, nk), dtype=bool))
        for contour in getattr(roi, "ContourSequence", []):
            if str(getattr(contour, "ContourGeometricType", "")) not in ("CLOSED_PLANAR", ""):
                continue
            points = np.array(contour.ContourData, dtype=float).reshape(-1, 3)
            ras = points * np.array([-1.0, -1.0, 1.0])
            voxels = (to_voxel @ np.c_[ras, np.ones(len(ras))].T).T[:, :3]
            k_values = voxels[:, 2]
            k = int(round(float(k_values.mean())))
            if np.ptp(k_values) > 0.5 or not 0 <= k < nk or abs(k_values.mean() - k) > 0.25:
                logger.warning("RTSTRUCT %s: a contour of %s is not on an axial slice; "
                               "skipped", rtstruct_path, name)
                continue
            canvas = Image.new("1", (ni, nj), 0)
            ImageDraw.Draw(canvas).polygon([(float(i), float(j)) for i, j, _ in voxels],
                                           outline=1, fill=1)
            mask[:, :, k] |= np.asarray(canvas, dtype=bool).T
    return out


# -- export ----------------------------------------------------------------

def to_nifti_bytes(labels_ijk: np.ndarray, volume) -> bytes:
    """A label volume as .nii.gz bytes, in the source file's voxel order and affine."""
    import gzip
    import io
    import nibabel as nib
    from potato.media.volumes import to_source_order
    dtype = np.uint8 if int(np.max(labels_ijk, initial=0)) <= 255 else np.uint16
    data = to_source_order(volume, labels_ijk).astype(dtype)
    image = nib.Nifti1Image(data, volume.source_affine)
    image.header.set_xyzt_units("mm")
    image.header["descrip"] = b"Potato label volume"
    raw = image.to_bytes()
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as gz:
        gz.write(raw)
    return buffer.getvalue()


def to_dicom_seg(labels: Sequence[str], label_masks: Dict[str, np.ndarray], volume,
                 *, series_description: str = "Potato segmentation",
                 annotator: Optional[str] = None,
                 label_codes: Optional[Dict[str, Dict[str, Dict[str, str]]]] = None,
                 sources: Optional[List[Any]] = None) -> Any:
    """A DICOM SEG (highdicom) referencing the DICOM series the volume came from.

    One segment per label with voxels, numbered in label order from 1.
    ``label_codes`` maps a label to its coded concepts (see
    ``volume_annotation.dicom_codes``); a label without an entry gets the
    generic SNOMED CT "Tissue" for category and type. Each segment's tracking
    ID is the label name, and the SR export reuses its tracking UID.

    By DICOM's rules the SEG copies the patient and study modules from its
    source images, so it carries the same identifying data as the series.
    """
    import highdicom as hd
    from potato.media.volumes import to_source_order

    if volume.kind != "dicom" or not volume.dicom_files:
        raise ValueError("DICOM SEG export needs a DICOM source")
    if sources is None:
        sources = source_datasets(volume)
    # The patient and study modules' Type 2 attributes must be present, even
    # if empty; de-identified series often drop them. Filled on the in-memory
    # copies only.
    for source in sources:
        for keyword in _TYPE2_COPIED:
            if keyword not in source:
                setattr(source, keyword, "")
    present = [label for label in labels if label_masks.get(label) is not None
               and label_masks[label].any()]
    if not present:
        raise ValueError("no label has any voxels to export")
    frames = []
    for label in present:
        source = to_source_order(volume, label_masks[label])          # [col, row, slice]
        stacked = np.ascontiguousarray(source.transpose(2, 1, 0))     # [slice, row, col]
        if volume.dicom_frames is not None:
            # One multi-frame source: its frames are in file order, which is
            # not necessarily the slice order the volume was built in.
            in_file_order = np.empty_like(stacked)
            in_file_order[volume.dicom_frames] = stacked
            stacked = in_file_order
        frames.append(stacked)
    pixel_array = np.stack(frames, axis=-1).astype(np.uint8)
    from potato.server_utils.schemas.volume_annotation import dicom_codes
    descriptions = []
    for n, label in enumerate(present, start=1):
        codes = (label_codes or {}).get(label) or dicom_codes({"name": label})
        region = codes.get("anatomic_region")
        descriptions.append(hd.seg.SegmentDescription(
            segment_number=n, segment_label=label[:64],
            segmented_property_category=_code(codes["category"]),
            segmented_property_type=_code(codes["type"]),
            algorithm_type=hd.seg.SegmentAlgorithmTypeValues.MANUAL,
            tracking_uid=hd.UID(), tracking_id=label[:64],
            anatomic_regions=[_code(region)] if region else None))
    from potato import __version__ as potato_version
    seg = hd.seg.Segmentation(
        source_images=sources, pixel_array=pixel_array,
        segmentation_type=hd.seg.SegmentationTypeValues.BINARY,
        segment_descriptions=descriptions,
        series_instance_uid=hd.UID(), series_number=900,
        sop_instance_uid=hd.UID(), instance_number=1,
        manufacturer="Potato", manufacturer_model_name="Potato annotation",
        software_versions=str(potato_version), device_serial_number="0",
        series_description=series_description[:64],
        # A username is not a DICOM person name (Family^Given); it goes in
        # the free-text description instead.
        content_description=(f"Annotator: {annotator}"[:64] if annotator else None))
    return seg


def _code(concept: Dict[str, str]):
    from highdicom.sr import CodedConcept
    return CodedConcept(value=str(concept["code"]), scheme_designator=str(concept["scheme"]),
                        meaning=str(concept["meaning"]))


def source_datasets(volume) -> List[Any]:
    """The volume's DICOM files, read once for both the SEG and the SR."""
    import pydicom
    return [pydicom.dcmread(path) for path in volume.dicom_files]


def segment_volumes_mm3(label_masks: Dict[str, np.ndarray], volume) -> Dict[str, float]:
    """Each label's volume in cubic millimetres: voxel count times voxel volume.

    The voxel volume is the absolute determinant of the affine's 3x3 part, so
    it holds for sheared and oblique grids as well as axis-aligned ones.
    """
    voxel = abs(float(np.linalg.det(np.asarray(volume.affine, dtype=float)[:3, :3])))
    return {label: float(np.count_nonzero(mask)) * voxel
            for label, mask in label_masks.items() if mask is not None}


def person_name(username: str) -> str:
    """A username as a DICOM person name: the family-name component only
    (``ada`` becomes ``ada^``).

    PN separates components with ``^`` and groups with ``=``, and a backslash
    separates values, so all three are replaced.
    """
    text = re.sub(r"[\\^=]", "_", str(username or "")).strip() or "anonymous"
    # The trailing caret marks a one-component name as intended.
    return text[:63] + "^"


def to_dicom_sr(seg, label_masks: Dict[str, np.ndarray], volume, sources: List[Any],
                *, annotator: Optional[str] = None,
                label_codes: Optional[Dict[str, Dict[str, Dict[str, str]]]] = None,
                series_description: str = "Potato measurements") -> Any:
    """A DICOM Comprehensive 3D SR holding a TID 1500 Measurement Report.

    One TID 1411 "Volumetric ROI Measurements" group per segment of ``seg``,
    each referencing that segment, typed with the label's coded concept,
    tracked by the segment's tracking ID and UID, and holding one measurement:
    the segment's volume in mm3 (SNOMED CT 118565006 "Volume", UCUM ``mm3``).
    The annotator is the person observer (TID 1003): the username as both
    the person name and the login name. The SEG and the source images are
    the evidence.
    """
    import highdicom as hd
    from pydicom.sr.codedict import codes

    observer = hd.sr.ObserverContext(
        observer_type=codes.DCM.Person,
        observer_identifying_attributes=hd.sr.PersonObserverIdentifyingAttributes(
            name=person_name(annotator), login_name=(str(annotator)[:64] if annotator else None)))
    context = hd.sr.ObservationContext(observer_person_context=observer)
    volumes = segment_volumes_mm3(label_masks, volume)
    from potato.server_utils.schemas.volume_annotation import dicom_codes
    groups = []
    for segment in seg.SegmentSequence:
        label = str(segment.SegmentLabel)
        codes_for = (label_codes or {}).get(label) or dicom_codes({"name": label})
        number = int(segment.SegmentNumber)
        tracking = hd.sr.TrackingIdentifier(
            uid=str(getattr(segment, "TrackingUID", "") or hd.UID()),
            identifier=str(getattr(segment, "TrackingID", "") or label)[:64])
        groups.append(hd.sr.VolumetricROIMeasurementsAndQualitativeEvaluations(
            tracking_identifier=tracking,
            # By series rather than per image: ReferencedSegment.from_segmentation
            # reads per-frame segment identification, which highdicom moves to
            # the shared functional groups when a SEG holds one segment.
            referenced_segment=hd.sr.ReferencedSegment(
                sop_class_uid=str(seg.SOPClassUID), sop_instance_uid=str(seg.SOPInstanceUID),
                segment_number=number,
                source_series=hd.sr.SourceSeriesForSegmentation(
                    str(sources[0].SeriesInstanceUID))),
            finding_type=_code(codes_for["type"]),
            finding_category=_code(codes_for["category"]),
            measurements=[hd.sr.Measurement(
                name=codes.SCT.Volume, value=round(volumes.get(label, 0.0), 4),
                unit=codes.UCUM.CubicMillimeter)]))
    report = hd.sr.MeasurementReport(
        observation_context=context,
        procedure_reported=hd.sr.CodedConcept("363679005", "SCT", "Imaging procedure"),
        imaging_measurements=groups)
    from potato import __version__ as potato_version
    return hd.sr.Comprehensive3DSR(
        evidence=[seg, *sources], content=report,
        series_instance_uid=hd.UID(), series_number=901,
        sop_instance_uid=hd.UID(), instance_number=1,
        manufacturer="Potato", is_complete=True, is_final=False, is_verified=False,
        series_description=series_description[:64],
        software_versions=str(potato_version))


#: Type 2 attributes highdicom copies from the source into the SEG.
_TYPE2_COPIED = ("PatientName", "PatientID", "PatientBirthDate", "PatientSex",
                 "StudyDate", "StudyTime", "ReferringPhysicianName", "StudyID",
                 "AccessionNumber")


# -- agreement -------------------------------------------------------------

def dice(a: np.ndarray, b: np.ndarray) -> Optional[float]:
    """2|A and B| / (|A| + |B|); None when both are empty."""
    a, b = np.asarray(a, dtype=bool), np.asarray(b, dtype=bool)
    total = int(a.sum()) + int(b.sum())
    if total == 0:
        return None
    return 2.0 * int(np.logical_and(a, b).sum()) / total
