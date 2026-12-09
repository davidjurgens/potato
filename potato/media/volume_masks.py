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
    volume's canonical voxel space through its affine and filled on the plane
    they lie on: an axial slice, or a coronal or sagittal one for a series
    acquired that way. Contours on one plane combine by the even-odd rule, so
    a contour inside another is a hole, as planning systems write them.
    Contours that do not fall on a plane of the grid are dropped with a
    warning rather than smeared onto the nearest one.
    """
    import pydicom

    ds = pydicom.dcmread(rtstruct_path)
    names = {int(r.ROINumber): str(r.ROIName) for r in getattr(ds, "StructureSetROISequence", [])}
    to_voxel = np.linalg.inv(volume.affine)
    shape = tuple(int(n) for n in volume.shape)
    out: Dict[str, np.ndarray] = {}
    for roi in getattr(ds, "ROIContourSequence", []):
        name = names.get(int(roi.ReferencedROINumber), f"ROI {roi.ReferencedROINumber}")
        mask = out.setdefault(name, np.zeros(shape, dtype=bool))
        for contour in getattr(roi, "ContourSequence", []):
            if str(getattr(contour, "ContourGeometricType", "")) not in ("CLOSED_PLANAR", ""):
                continue
            points = np.array(contour.ContourData, dtype=float).reshape(-1, 3)
            ras = points * np.array([-1.0, -1.0, 1.0])
            voxels = (to_voxel @ np.c_[ras, np.ones(len(ras))].T).T[:, :3]
            placed = _contour_plane(voxels, shape)
            if placed is None:
                logger.warning("RTSTRUCT %s: a contour of %s is not on a slice of the "
                               "volume's grid; skipped", rtstruct_path, name)
                continue
            axis, index = placed
            across = [a for a in range(3) if a != axis]
            plane = _fill_polygon(voxels[:, across], (shape[across[0]], shape[across[1]]))
            selector = [slice(None)] * 3
            selector[axis] = index
            mask[tuple(selector)] ^= plane
    return out


def _contour_plane(voxels: np.ndarray, shape: Sequence[int]) -> Optional[Tuple[int, int]]:
    """(axis, index) of the grid plane a contour lies on, axial first, or None."""
    for axis in (2, 1, 0):
        values = voxels[:, axis]
        index = int(round(float(values.mean())))
        if np.ptp(values) <= 0.5 and 0 <= index < shape[axis] \
                and abs(values.mean() - index) <= 0.25:
            return axis, index
    return None


def _fill_polygon(points: np.ndarray, size: Tuple[int, int]) -> np.ndarray:
    """A closed polygon over voxel-centre coordinates (first, second axis) as
    a boolean [first, second] plane: every voxel whose centre is inside it
    (even-odd) or on its outline.

    Voxel centres are whole coordinates. A contour traced through the centres
    of a mask's edge voxels therefore fills back to exactly that mask, and a
    one- or two-point contour fills the voxels under its points. (PIL's
    polygon fill, used here before, truncates fractional vertices, which
    shifted fills by up to a voxel.)
    """
    na, nb = int(size[0]), int(size[1])
    out = np.zeros((na, nb), dtype=bool)
    p = np.asarray(points, dtype=float).reshape(-1, 2)
    if not len(p) or not np.all(np.isfinite(p)):
        return out
    q = np.roll(p, -1, axis=0)
    # Interior: scan each line of constant second coordinate, pair up the
    # crossings, and fill the centres strictly between each pair.
    low = max(int(np.ceil(p[:, 1].min())), 0)
    high = min(int(np.floor(p[:, 1].max())), nb - 1)
    for b in range(low, high + 1):
        crosses = (p[:, 1] > b) != (q[:, 1] > b)
        if not crosses.any():
            continue
        pc, qc = p[crosses], q[crosses]
        at = np.sort(pc[:, 0] + (b - pc[:, 1]) * (qc[:, 0] - pc[:, 0]) / (qc[:, 1] - pc[:, 1]))
        for start, stop in zip(at[0::2], at[1::2]):
            first = max(int(np.floor(start)) + 1, 0)
            last = min(int(np.ceil(stop)) - 1, na - 1)
            if first <= last:
                out[first:last + 1, b] = True
    # Outline: the centres each edge passes through. An edge between whole
    # coordinates meets them at steps of 1/max(|da|, |db|) of its length.
    for (a0, b0), (a1, b1) in zip(p, q):
        steps = max(int(np.ceil(max(abs(a1 - a0), abs(b1 - b0)))), 1)
        t = np.linspace(0.0, 1.0, steps + 1)
        a, b = a0 + t * (a1 - a0), b0 + t * (b1 - b0)
        whole = (np.abs(a - np.rint(a)) < 1e-6) & (np.abs(b - np.rint(b)) < 1e-6)
        ai, bi = np.rint(a[whole]).astype(int), np.rint(b[whole]).astype(int)
        keep = (ai >= 0) & (ai < na) & (bi >= 0) & (bi < nb)
        out[ai[keep], bi[keep]] = True
    return out


# -- DICOM SEG import --------------------------------------------------------

def seg_masks(seg_path: str, volume) -> List[Dict[str, Any]]:
    """Each segment of a DICOM SEG as a boolean [i, j, k] mask on ``volume``.

    Returns ``[{"number": n, "label": SegmentLabel, "mask": array}]`` in
    segment order. The SEG must reference the DICOM series ``volume`` was
    read from (its SeriesInstanceUID and FrameOfReferenceUID) and have that
    series' rows and columns; a SEG made on another series, or on a NIfTI
    volume, is refused with the reason (ValueError), since nothing is
    resampled. A FRACTIONAL segment is taken where its value is at least 0.5.
    """
    import highdicom as hd
    import pydicom
    from potato.media.volumes import from_source_order

    ds = pydicom.dcmread(seg_path)
    if str(getattr(ds, "Modality", "")) != "SEG" or "SegmentSequence" not in ds:
        raise ValueError("the file is not a DICOM Segmentation (Modality SEG)")
    if volume.kind != "dicom" or not volume.dicom_files:
        raise ValueError("a DICOM SEG is laid on the DICOM series it references, and this "
                         "item's volume is not a DICOM series. Use a label map (NIfTI) for it")
    source = pydicom.dcmread(volume.dicom_files[0], stop_before_pixels=True)
    series_uid = str(getattr(source, "SeriesInstanceUID", ""))
    referenced = {str(item.SeriesInstanceUID): item
                  for item in getattr(ds, "ReferencedSeriesSequence", None) or []}
    if series_uid not in referenced:
        named = ", ".join(sorted(referenced)) or "no series"
        raise ValueError(f"the SEG references {named}, not this item's series "
                         f"({series_uid}). It was made on another series")
    frame_uid = str(getattr(source, "FrameOfReferenceUID", "") or "")
    seg_frame_uid = str(getattr(ds, "FrameOfReferenceUID", "") or "")
    if frame_uid and seg_frame_uid and frame_uid != seg_frame_uid:
        raise ValueError("the SEG's frame of reference is not the series'; it does not "
                         "sit on this series' grid")
    rows, cols = int(getattr(source, "Rows", 0)), int(getattr(source, "Columns", 0))
    if (int(ds.Rows), int(ds.Columns)) != (rows, cols):
        raise ValueError(f"the SEG's frames are {int(ds.Rows)} x {int(ds.Columns)} and the "
                         f"series' images {rows} x {cols}; it is not on this series' grid")
    instance_uids = ([str(source.SOPInstanceUID)] if volume.dicom_frames is not None
                     else [str(pydicom.dcmread(path, stop_before_pixels=True).SOPInstanceUID)
                           for path in volume.dicom_files])
    known = set(instance_uids)
    stray = [str(item.ReferencedSOPInstanceUID)
             for item in getattr(referenced[series_uid], "ReferencedInstanceSequence", None) or []
             if str(item.ReferencedSOPInstanceUID) not in known]
    if stray:
        raise ValueError(f"the SEG references {len(stray)} image(s) that are not in this "
                         f"item's series")
    seg = hd.seg.Segmentation.from_dataset(ds)
    numbers = [int(item.SegmentNumber) for item in ds.SegmentSequence]
    if volume.dicom_frames is not None:
        pixels = seg.get_pixels_by_source_frame(
            source_sop_instance_uid=instance_uids[0],
            source_frame_numbers=[int(f) + 1 for f in volume.dicom_frames],
            segment_numbers=numbers, combine_segments=False,
            assert_missing_frames_are_empty=True)
    else:
        pixels = seg.get_pixels_by_source_instance(
            source_sop_instance_uids=instance_uids, segment_numbers=numbers,
            combine_segments=False, assert_missing_frames_are_empty=True)
    # [slice, row, col, segment], slice k being source slice k.
    out = []
    for n, item in enumerate(ds.SegmentSequence):
        source_order = np.asarray(pixels[..., n]).transpose(2, 1, 0) >= 0.5   # [col, row, slice]
        mask = np.ascontiguousarray(from_source_order(volume, source_order))
        if tuple(mask.shape) != tuple(volume.shape):
            raise ValueError("the SEG's frames do not cover this series' grid")
        out.append({"number": int(item.SegmentNumber),
                    "label": str(getattr(item, "SegmentLabel", "") or ""), "mask": mask})
    return out


#: A segment label that says nothing but its number.
_GENERIC_SEGMENT = re.compile(r"^((segment|label|roi)\s*#?\s*)?\d*$", re.IGNORECASE)


def match_segments(segments: List[Dict[str, Any]], labels: Sequence[str],
                   values: Dict[str, int]) -> Tuple[Dict[str, np.ndarray], List[str]]:
    """Segments matched to scheme labels: by SegmentLabel (case-insensitive);
    a segment with no label or a generic one ("Segment 2", "3") is matched by
    its SegmentNumber against a label's ``value`` instead. A named segment
    that names no label is not matched by number, so "Liver" never lands on
    whatever label happens to have its number. Returns ``({label: mask},
    unmatched)``, unmatched as ``"<number>: <segment label>"``. Two segments
    on one label are merged."""
    by_name = {str(label).lower(): str(label) for label in labels}
    by_value = {int(v): str(name) for name, v in (values or {}).items()}
    found: Dict[str, np.ndarray] = {}
    unmatched = []
    for segment in segments:
        name = segment["label"].strip()
        label = by_name.get(name.lower())
        if label is None and _GENERIC_SEGMENT.match(name):
            label = by_value.get(int(segment["number"]))
        if label is None:
            unmatched.append(f"{segment['number']}: {segment['label']}".rstrip(": "))
        elif label in found:
            found[label] = found[label] | segment["mask"]
        else:
            found[label] = segment["mask"]
    return found, unmatched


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


# -- RTSTRUCT export ---------------------------------------------------------

#: The SOP class of an RT Structure Set.
RTSTRUCT_SOP_CLASS = "1.2.840.10008.5.1.4.1.1.481.3"

#: Moore neighbourhood, clockwise from north, as (row, column) steps.
_MOORE = ((-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1))


def _trace(region: np.ndarray) -> List[Tuple[int, int]]:
    """The boundary of one connected region (2D boolean, [row, col]) as the
    centres of its edge pixels in order, by Moore-neighbour tracing with
    Jacob's stopping rule. One pixel gives one point."""
    padded = np.pad(np.asarray(region, dtype=bool), 1)
    rows, cols = np.nonzero(padded)
    start = (int(rows[0]), int(cols[0]))         # topmost, then leftmost: west is empty
    contour = [start]
    current, back = start, 6                     # entered from the west
    first_step = None
    for _ in range(4 * int(padded.sum()) + 8):
        for turn in range(1, 9):
            direction = (back + turn) % 8
            candidate = (current[0] + _MOORE[direction][0], current[1] + _MOORE[direction][1])
            if padded[candidate]:
                break
        else:
            break                                # a lone pixel
        previous = (back + turn - 1) % 8
        behind = (current[0] + _MOORE[previous][0], current[1] + _MOORE[previous][1])
        step = (current, candidate)
        if first_step is None:
            first_step = step
        elif step == first_step:
            break
        current = candidate
        back = _MOORE.index((behind[0] - current[0], behind[1] - current[1]))
        contour.append(current)
    if len(contour) > 1 and contour[-1] == start:
        contour.pop()
    return [(r - 1, c - 1) for r, c in contour]


def plane_contours(plane: np.ndarray) -> List[np.ndarray]:
    """Closed contours that rebuild a 2D mask by the even-odd rule.

    One contour per 8-connected region (its outer edge) and one per hole (a
    4-connected run of background that does not reach the edge of the
    plane), each through the centres of the edge pixels, as (row, column)
    arrays. A contour of one or two pixels is drawn as a small square
    around them, so every contour has at least three points.
    """
    from scipy.ndimage import label as connected
    plane = np.asarray(plane, dtype=bool)
    out: List[np.ndarray] = []
    regions, count = connected(plane, structure=np.ones((3, 3), dtype=int))
    holes, hole_count = connected(np.pad(~plane, 1, constant_values=True))   # 4-connected
    outside = set(np.unique(np.concatenate([holes[0], holes[-1], holes[:, 0], holes[:, -1]])))
    holes = holes[1:-1, 1:-1]
    pieces = [regions == n for n in range(1, count + 1)]
    pieces += [holes == n for n in range(1, hole_count + 1) if n not in outside]
    for piece in pieces:
        points = _trace(piece)
        if len(set(points)) < 3:
            # Too few points to enclose anything: a square 0.4 of a pixel
            # around the pixels, which fills exactly them.
            rows = [p[0] for p in points]
            cols = [p[1] for p in points]
            r0, r1, c0, c1 = min(rows) - 0.4, max(rows) + 0.4, min(cols) - 0.4, max(cols) + 0.4
            points = [(r0, c0), (r0, c1), (r1, c1), (r1, c0)]
        out.append(np.asarray(points, dtype=float))
    return out


def _decimal_string(value: float) -> str:
    """A coordinate as a DICOM decimal string (at most 16 characters)."""
    text = f"{float(value):.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _rgb(color: Any, index: int) -> List[int]:
    text = str(color or "").strip().lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    try:
        if len(text) == 6:
            return [int(text[n:n + 2], 16) for n in (0, 2, 4)]
    except ValueError:
        pass
    fallback = ((230, 25, 75), (60, 180, 75), (255, 225, 25), (0, 130, 200), (245, 130, 48))
    return list(fallback[index % len(fallback)])


def to_rtstruct(labels: Sequence[str], label_masks: Dict[str, np.ndarray], volume, *,
                sources: Optional[List[Any]] = None, annotator: Optional[str] = None,
                label_colors: Optional[Dict[str, Any]] = None,
                series_description: str = "Potato contours") -> Any:
    """An RT Structure Set referencing the DICOM series the volume came from.

    One ROI per label with voxels, numbered in label order from 1, its
    contours drawn on the series' own image planes: per slice, one closed
    contour around each region and one around each hole (the even-odd rule
    rtstruct_masks reads back), through the centres of the edge voxels, in
    patient coordinates (LPS mm). Each contour references the image (or the
    frame of a multi-frame image) it lies on. Like a SEG, it copies the
    patient and study modules from the series, so it carries the same
    identifying data.
    """
    import datetime as _dt
    import pydicom
    from pydicom.dataset import Dataset, FileMetaDataset
    from pydicom.sequence import Sequence as DicomSequence
    from pydicom.uid import ExplicitVRLittleEndian, generate_uid
    from potato.media.volumes import to_source_order

    if volume.kind != "dicom" or not volume.dicom_files:
        raise ValueError("RTSTRUCT export needs a DICOM source")
    if sources is None:
        sources = source_datasets(volume)
    present = [label for label in labels if label_masks.get(label) is not None
               and label_masks[label].any()]
    if not present:
        raise ValueError("no label has any voxels to export")
    first = sources[0]
    multiframe = volume.dicom_frames is not None
    # Source slice k: which image (and frame) it is.
    if multiframe:
        references = [(str(first.SOPClassUID), str(first.SOPInstanceUID), int(f) + 1)
                      for f in volume.dicom_frames]
    else:
        references = [(str(ds.SOPClassUID), str(ds.SOPInstanceUID), None) for ds in sources]
    to_lps = np.diag([-1.0, -1.0, 1.0, 1.0]) @ np.asarray(volume.source_affine, dtype=float)

    def image_ref(k):
        item = Dataset()
        item.ReferencedSOPClassUID, item.ReferencedSOPInstanceUID = references[k][:2]
        if references[k][2] is not None:
            item.ReferencedFrameNumber = references[k][2]
        return item

    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = RTSTRUCT_SOP_CLASS
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = Dataset()
    ds.file_meta = meta
    ds.preamble = b"\0" * 128          # so save_as writes a DICOM file under pydicom 2 and 3
    ds.SOPClassUID, ds.SOPInstanceUID = RTSTRUCT_SOP_CLASS, meta.MediaStorageSOPInstanceUID
    for keyword in _TYPE2_COPIED + ("PatientBirthTime", "OtherPatientIDs", "StudyDescription"):
        if keyword in first:
            setattr(ds, keyword, first.data_element(keyword).value)
        elif keyword in _TYPE2_COPIED:
            setattr(ds, keyword, "")
    ds.StudyInstanceUID = str(first.StudyInstanceUID)
    ds.Modality = "RTSTRUCT"
    ds.SeriesInstanceUID = generate_uid()
    ds.SeriesNumber = 902
    ds.InstanceNumber = 1
    ds.SeriesDescription = series_description[:64]
    ds.Manufacturer = "Potato"
    ds.ManufacturerModelName = "Potato annotation"
    from potato import __version__ as potato_version
    ds.SoftwareVersions = str(potato_version)
    now = _dt.datetime.now()
    ds.StructureSetLabel = "Potato"
    ds.StructureSetDate, ds.StructureSetTime = now.strftime("%Y%m%d"), now.strftime("%H%M%S")
    ds.InstanceCreationDate, ds.InstanceCreationTime = ds.StructureSetDate, ds.StructureSetTime
    if annotator:
        # A username is not a DICOM person name; it goes in free text.
        ds.StructureSetDescription = f"Annotator: {annotator}"[:1024]
    frame_uid = str(getattr(first, "FrameOfReferenceUID", "") or "")
    if not frame_uid:
        raise ValueError("the series has no FrameOfReferenceUID for the contours to refer to")

    series_ref = Dataset()
    series_ref.SeriesInstanceUID = str(first.SeriesInstanceUID)
    series_ref.ContourImageSequence = DicomSequence(
        [image_ref(k) for k in range(len(references))])
    study_ref = Dataset()
    study_ref.ReferencedSOPClassUID = "1.2.840.10008.3.1.2.3.1"     # Detached Study Management
    study_ref.ReferencedSOPInstanceUID = ds.StudyInstanceUID
    study_ref.RTReferencedSeriesSequence = DicomSequence([series_ref])
    frame_ref = Dataset()
    frame_ref.FrameOfReferenceUID = frame_uid
    frame_ref.RTReferencedStudySequence = DicomSequence([study_ref])
    ds.ReferencedFrameOfReferenceSequence = DicomSequence([frame_ref])

    rois, contours_seq, observations = [], [], []
    for number, label in enumerate(present, start=1):
        roi = Dataset()
        roi.ROINumber = number
        roi.ReferencedFrameOfReferenceUID = frame_uid
        roi.ROIName = label[:64]
        roi.ROIGenerationAlgorithm = "MANUAL"
        rois.append(roi)
        source = to_source_order(volume, label_masks[label])          # [col, row, slice]
        items = []
        for k in range(source.shape[2]):
            plane = source[:, :, k]
            if not plane.any():
                continue
            for points in plane_contours(plane):                       # (col, row) pairs
                voxels = np.c_[points, np.full(len(points), k), np.ones(len(points))]
                lps = (to_lps @ voxels.T).T[:, :3]
                item = Dataset()
                item.ContourImageSequence = DicomSequence([image_ref(k)])
                item.ContourGeometricType = "CLOSED_PLANAR"
                item.NumberOfContourPoints = len(lps)
                item.ContourData = [_decimal_string(v) for v in lps.ravel()]
                items.append(item)
        contour = Dataset()
        contour.ROIDisplayColor = _rgb((label_colors or {}).get(label), number - 1)
        contour.ReferencedROINumber = number
        contour.ContourSequence = DicomSequence(items)
        contours_seq.append(contour)
        observation = Dataset()
        observation.ObservationNumber = number
        observation.ReferencedROINumber = number
        observation.RTROIInterpretedType = ""
        observation.ROIInterpreter = ""
        observations.append(observation)
    ds.StructureSetROISequence = DicomSequence(rois)
    ds.ROIContourSequence = DicomSequence(contours_seq)
    ds.RTROIObservationsSequence = DicomSequence(observations)
    ds.ApprovalStatus = "UNAPPROVED"
    pydicom.dataset.validate_file_meta(ds.file_meta, enforce_standard=True)
    return ds


# -- agreement -------------------------------------------------------------

def dice(a: np.ndarray, b: np.ndarray) -> Optional[float]:
    """2|A and B| / (|A| + |B|); None when both are empty."""
    a, b = np.asarray(a, dtype=bool), np.asarray(b, dtype=bool)
    total = int(a.sum()) + int(b.sum())
    if total == 0:
        return None
    return 2.0 * int(np.logical_and(a, b).sum()) / total
