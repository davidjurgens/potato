"""
Exports for volume_annotation: a NIfTI label volume, and a DICOM SEG.

``volume_nifti`` writes, per annotator and item,
``<user>/<item>__<schema>.nii.gz``: one label volume in the source file's own
voxel order and affine, each label as its ``value`` (the label's position in
the list unless the config or a ``label_lut`` gives one; 0 is background;
uint8 when every value fits, uint16 otherwise) and
``<item>__<schema>__shapes.json`` with the boxes and polygons in voxel
coordinates, plus one ``labels__<schema>.json`` per scheme, at the top of the
export, mapping values to names. Works for every volume source the viewer
reads (DICOM, NIfTI, MGZ, NRRD, MetaImage, Analyze, MINC).

``bids_dseg`` writes the same label volumes as a BIDS derivative dataset
(``dataset_description.json``, then per item
``sub-<s>/[ses-<x>/]anat/sub-<s>[_ses-<x>]_desc-<annotator>_dseg.nii.gz``
with its ``_dseg.tsv`` (index, name, color) and ``_dseg.json`` sidecar).

``dicom_seg`` writes ``<user>/<item>__<schema>.dcm``: a binary DICOM
Segmentation (one segment per label with voxels) referencing the source
series, for PACS and clinical viewers. DICOM sources only. Each segment
carries the label's coded concepts (the label's ``dicom:`` codes, or SNOMED
CT "Tissue" by default). By DICOM's rules a SEG copies the patient and study
modules from the images it segments, so it carries the same identifying data
as the series.

``dicom_sr`` writes the same SEG and, beside it, ``<item>__<schema>__sr.dcm``:
a Comprehensive 3D SR whose content is a TID 1500 Measurement Report, one
TID 1411 volumetric group per segment with its volume in mm3, the annotator
as the person observer.

``dicom_rtstruct`` writes ``<user>/<item>__<schema>__rtstruct.dcm``: an RT
Structure Set referencing the source series, one ROI per label with voxels,
for radiotherapy planning systems. DICOM sources only. Each slice's mask is
written as closed contours through the centres of its edge voxels, one per
region and one per hole (even-odd), on the series' own image planes.

All of them need the `volumes` extra (pydicom, nibabel, highdicom).
"""

import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from .base import BaseExporter, ExportContext, ExportResult
from .option_safety import safe_path_part, safe_user_part

logger = logging.getLogger(__name__)


def _volume_schemes(context):
    return [s for s in context.schemas if s.get("annotation_type") == "volume_annotation"]


def _label_names(scheme) -> List[str]:
    out = []
    for item in scheme.get("labels") or []:
        name = item if isinstance(item, str) else (item or {}).get("name")
        if name:
            out.append(str(name))
    return out


#: The user id adjudicated masks are exported under; no real user is called this.
ADJUDICATED = "__adjudicated__"


def _parse(value):
    if isinstance(value, dict) and "_data" in value:
        value = value["_data"]
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, dict) and "masks" in value else None


def _records(context, scheme):
    """(record, item, annotation dict) for every stored answer on ``scheme``,
    then every adjudicated decision on it (user id ``ADJUDICATED``)."""
    for record in context.annotations:
        value = _parse((record.get("labels") or {}).get(scheme.get("name")))
        if value is None:
            continue
        yield record, context.items.get(str(record.get("instance_id"))) or {}, value
    from potato.export.adjudication_exporter import _load_decisions
    for decision in _load_decisions(context) if context.config.get("adjudication") else []:
        value = _parse((decision.get("label_decisions") or {}).get(scheme.get("name")))
        if value is None:
            continue
        iid = str(decision.get("instance_id", ""))
        yield {"user_id": ADJUDICATED, "instance_id": iid}, context.items.get(iid) or {}, value


def _open(context, scheme, item, annotation):
    from potato.media.volumes import open_item_volume
    path = item.get(scheme.get("source_field") or "volume") or annotation.get("volume")
    if not isinstance(path, str) or not path:
        raise ValueError("the item names no volume")
    return open_item_volume(context.config, path)


class _VolumeExporter(BaseExporter):
    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        if not _volume_schemes(context):
            return False, "No volume_annotation schema found in config"
        try:
            import nibabel  # noqa: F401
            import pydicom  # noqa: F401
        except ImportError:
            return False, "needs pip install 'potato-annotation[volumes]'"
        return True, ""

    def _base(self, output_path, record):
        user = record.get("user_id")
        folder = os.path.join(output_path, "adjudicated" if user == ADJUDICATED
                              else safe_user_part(user))
        os.makedirs(folder, exist_ok=True)
        return folder


class VolumeNiftiExporter(_VolumeExporter):
    format_name = "volume_nifti"
    description = "Volume masks as NIfTI label volumes (source geometry), with label table and shapes"
    file_extensions = [".nii.gz", ".json"]

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        from potato.media.volume_masks import labelmap, to_nifti_bytes
        from potato.server_utils.schemas.volume_annotation import label_values
        files, warnings = [], []
        n_items = 0
        for scheme in _volume_schemes(context):
            names = _label_names(scheme)
            values = label_values(scheme)
            table = os.path.join(output_path, f"labels__{safe_path_part(scheme['name'])}.json")
            os.makedirs(output_path, exist_ok=True)
            with open(table, "w", encoding="utf-8") as fh:
                json.dump({"0": "background", **{str(values[name]): name for name in names}},
                          fh, indent=2)
            files.append(table)
            for record, item, annotation in _records(context, scheme):
                instance = str(record.get("instance_id"))
                try:
                    volume = _open(context, scheme, item, annotation)
                except Exception as exc:
                    warnings.append(f"{instance}: {exc}")
                    continue
                stored_shape = annotation.get("shape")
                if stored_shape and list(stored_shape) != list(volume.shape):
                    warnings.append(f"{instance}: the annotation was drawn on a volume of "
                                    f"shape {stored_shape}, the file is now {list(volume.shape)}; "
                                    f"skipped")
                    continue
                folder = self._base(output_path, record)
                stem = f"{safe_path_part(instance)}__{safe_path_part(scheme['name'])}"
                path = os.path.join(folder, f"{stem}.nii.gz")
                with open(path, "wb") as fh:
                    fh.write(to_nifti_bytes(labelmap(annotation, volume.shape, names, values),
                                            volume))
                files.append(path)
                shapes = annotation.get("shapes") or []
                if shapes:
                    shape_path = os.path.join(folder, f"{stem}__shapes.json")
                    with open(shape_path, "w", encoding="utf-8") as fh:
                        json.dump({"coordinates": "canonical RAS+ voxel (i, j, k)",
                                   "shapes": shapes}, fh, indent=2)
                    files.append(shape_path)
                n_items += 1
        return ExportResult(success=True, format_name=self.format_name, files_written=files,
                            warnings=warnings, stats={"num_items": n_items})


def _bids_label(text: str) -> str:
    """A BIDS entity value: letters and digits only."""
    return re.sub(r"[^A-Za-z0-9]+", "", str(text))


class BidsDsegExporter(_VolumeExporter):
    """Label volumes as a BIDS derivative dataset of ``_dseg`` images.

    The subject is the item field named by the scheme's
    ``bids_subject_field`` (the item id when unset) and the session the
    field named by ``bids_session_field`` (none when unset); both are cut
    down to letters and digits, as BIDS entity values must be. ``desc`` is
    ``rater<N>``, raters numbered in sorted user-id order, and ``raters.tsv``
    at the top maps each number to its user id: a derivative is made to be
    shared, and user ids are often email addresses. ``bids_desc: user_id``
    puts the user id itself in the name instead. With more than one volume
    scheme, ``desc`` starts with the scheme name. Each image gets a ``_dseg.tsv`` (index, name,
    color) and a ``_dseg.json`` sidecar with ``Manual: true`` and the source
    volume under ``Sources``. Nothing is resampled: an image is in the
    source's own voxel grid and affine.
    """
    format_name = "bids_dseg"
    description = "Volume masks as a BIDS derivative dataset of _dseg images with dseg.tsv tables"
    file_extensions = [".nii.gz", ".tsv", ".json"]

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        from potato import __version__ as potato_version
        from potato.media.volume_masks import labelmap, to_nifti_bytes
        from potato.server_utils.schemas.volume_annotation import _labels, label_values
        files, warnings, seen = [], [], set()
        n_items = 0
        os.makedirs(output_path, exist_ok=True)
        description = os.path.join(output_path, "dataset_description.json")
        with open(description, "w", encoding="utf-8") as fh:
            json.dump({"Name": "Potato manual segmentations", "BIDSVersion": "1.9.0",
                       "DatasetType": "derivative",
                       "GeneratedBy": [{"Name": "Potato", "Version": str(potato_version),
                                        "Description": "Manual segmentation"}]}, fh, indent=2)
        files.append(description)
        schemes = _volume_schemes(context)
        raters = sorted({str(record.get("user_id")) for scheme in schemes
                         for record, _item, _annotation in _records(context, scheme)}
                        - {ADJUDICATED})
        rater_number = {user: n for n, user in enumerate(raters, start=1)}
        if any((scheme.get("bids_desc") or "rater") == "rater" for scheme in schemes) and raters:
            table_path = os.path.join(output_path, "raters.tsv")
            with open(table_path, "w", encoding="utf-8") as fh:
                fh.write("rater\tuser_id\n" + "".join(
                    f"rater{rater_number[user]}\t{user}\n" for user in raters))
            files.append(table_path)
            warnings.append("raters.tsv maps rater numbers to user ids; remove it before "
                            "sharing the dataset")
        for scheme in schemes:
            labels = _labels(scheme.get("labels"))
            names = [label["name"] for label in labels]
            values = label_values(scheme)
            table = "index\tname\tcolor\n" + "".join(
                f"{label['value']}\t{label['name']}\t{label['color']}\n" for label in labels)
            for record, item, annotation in _records(context, scheme):
                instance = str(record.get("instance_id"))
                try:
                    volume = _open(context, scheme, item, annotation)
                except Exception as exc:
                    warnings.append(f"{instance}: {exc}")
                    continue
                stored_shape = annotation.get("shape")
                if stored_shape and list(stored_shape) != list(volume.shape):
                    warnings.append(f"{instance}: the annotation was drawn on a volume of "
                                    f"shape {stored_shape}, the file is now {list(volume.shape)}; "
                                    f"skipped")
                    continue
                subject_field = scheme.get("bids_subject_field")
                subject = _bids_label(item.get(subject_field) if subject_field else instance)
                session_field = scheme.get("bids_session_field")
                session = _bids_label(item.get(session_field) or "") if session_field else ""
                if record.get("user_id") == ADJUDICATED:
                    desc = "adjudicated"
                elif (scheme.get("bids_desc") or "rater") == "user_id":
                    desc = _bids_label(record.get("user_id")) or "anonymous"
                else:
                    desc = f"rater{rater_number[str(record.get('user_id'))]}"
                if len(schemes) > 1:
                    desc = _bids_label(scheme["name"]) + desc
                if not subject:
                    warnings.append(f"{instance}: no subject (field "
                                    f"{subject_field or 'id'} is empty); skipped")
                    continue
                folder = os.path.join(output_path, f"sub-{subject}",
                                      *( [f"ses-{session}"] if session else []), "anat")
                stem = f"sub-{subject}" + (f"_ses-{session}" if session else "") + f"_desc-{desc}"
                base, n = stem, 2
                while os.path.join(folder, stem) in seen:
                    # Two items of one subject and session, or two names that
                    # are the same once cut to letters and digits.
                    stem = f"{base}{n}"
                    n += 1
                if stem != base:
                    warnings.append(f"{instance}: {base}_dseg already exists; written as "
                                    f"{stem}_dseg")
                seen.add(os.path.join(folder, stem))
                os.makedirs(folder, exist_ok=True)
                image = os.path.join(folder, f"{stem}_dseg.nii.gz")
                with open(image, "wb") as fh:
                    fh.write(to_nifti_bytes(labelmap(annotation, volume.shape, names, values),
                                            volume))
                tsv = os.path.join(folder, f"{stem}_dseg.tsv")
                with open(tsv, "w", encoding="utf-8") as fh:
                    fh.write(table)
                sidecar = os.path.join(folder, f"{stem}_dseg.json")
                source = item.get(scheme.get("source_field") or "volume") or annotation.get("volume")
                with open(sidecar, "w", encoding="utf-8") as fh:
                    json.dump({"Manual": True, "Sources": [str(source)],
                               # desc, not the user id: raters.tsv is the
                               # only file that names anyone.
                               "Description": f"Potato item {instance}, schema {scheme['name']}, "
                                              f"{desc}"}, fh, indent=2)
                files += [image, tsv, sidecar]
                n_items += 1
        return ExportResult(success=True, format_name=self.format_name, files_written=files,
                            warnings=warnings, stats={"num_items": n_items})


class DicomSegExporter(_VolumeExporter):
    format_name = "dicom_seg"
    description = "Volume masks as DICOM Segmentation objects referencing the source series"
    file_extensions = [".dcm"]
    #: Also write a TID 1500 measurement report beside each SEG.
    with_sr = False

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        ok, reason = super().can_export(context)
        if not ok:
            return ok, reason
        try:
            import highdicom  # noqa: F401
        except ImportError:
            return False, "needs highdicom: pip install 'potato-annotation[volumes]'"
        return True, ""

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        from potato.media.volume_masks import (label_volume, source_datasets, to_dicom_seg,
                                               to_dicom_sr)
        from potato.server_utils.schemas.volume_annotation import label_dicom_codes
        files, warnings = [], []
        not_dicom = []
        n_reports = 0
        for scheme in _volume_schemes(context):
            names = _label_names(scheme)
            try:
                codes = label_dicom_codes(scheme)
            except ValueError as exc:
                warnings.append(f"{scheme.get('name')}: {exc}")
                continue
            for record, item, annotation in _records(context, scheme):
                instance = str(record.get("instance_id"))
                try:
                    volume = _open(context, scheme, item, annotation)
                except Exception as exc:
                    warnings.append(f"{instance}: {exc}")
                    continue
                if volume.kind != "dicom":
                    not_dicom.append(instance)
                    continue
                stored_shape = annotation.get("shape")
                if stored_shape and list(stored_shape) != list(volume.shape):
                    warnings.append(f"{instance}: the annotation was drawn on a volume of "
                                    f"shape {stored_shape}, the series is now "
                                    f"{list(volume.shape)}; skipped")
                    continue
                masks = {name: label_volume(annotation, volume.shape, name) for name in names}
                if not any(mask.any() for mask in masks.values()):
                    continue
                annotator = str(record.get("user_id"))
                try:
                    sources = source_datasets(volume)
                    seg = to_dicom_seg(names, masks, volume, annotator=annotator,
                                       series_description=f"Potato {scheme['name']}",
                                       label_codes=codes, sources=sources)
                except Exception as exc:
                    warnings.append(f"{instance}: the SEG could not be built: {exc}")
                    continue
                folder = self._base(output_path, record)
                stem = f"{safe_path_part(instance)}__{safe_path_part(scheme['name'])}"
                path = os.path.join(folder, f"{stem}.dcm")
                seg.save_as(path)
                files.append(path)
                if not self.with_sr:
                    continue
                try:
                    sr = to_dicom_sr(seg, masks, volume, sources, annotator=annotator,
                                     label_codes=codes,
                                     series_description=f"Potato {scheme['name']} volumes")
                except Exception as exc:
                    warnings.append(f"{instance}: the SR could not be built: {exc}")
                    continue
                sr_path = os.path.join(folder, f"{stem}__sr.dcm")
                sr.save_as(sr_path)
                files.append(sr_path)
                n_reports += 1
        if not_dicom:
            warnings.append(f"{len(set(not_dicom))} item(s) are not DICOM series, and a SEG "
                            f"references DICOM images; use volume_nifti for them: "
                            f"{', '.join(sorted(set(not_dicom))[:10])}")
        stats = {"num_files": len(files)}
        if self.with_sr:
            stats["num_reports"] = n_reports
        return ExportResult(success=True, format_name=self.format_name, files_written=files,
                            warnings=warnings, stats=stats)


class DicomSrExporter(DicomSegExporter):
    """The SEG plus a DICOM SR measurement report (TID 1500) that references it.

    Both are written together because the SR points at the SEG by its SOP
    Instance UID: a SEG written by a separate ``dicom_seg`` run gets a new
    UID, and the report would then reference an object that does not exist.
    """
    format_name = "dicom_sr"
    description = ("Volume masks as a DICOM SEG plus a Comprehensive 3D SR (TID 1500) "
                   "with each segment's volume and the annotator as observer")
    file_extensions = [".dcm"]
    with_sr = True


class DicomRtstructExporter(_VolumeExporter):
    """Volume masks as an RT Structure Set (RTSTRUCT) per annotator and item.

    Read back by Potato's own RTSTRUCT prefill, the contours rebuild the
    painted masks voxel for voxel for masks without one-voxel diagonal
    necks; see ``volume_masks.plane_contours``. Like a SEG, the file copies
    the patient and study modules of the series it references.
    """
    format_name = "dicom_rtstruct"
    description = "Volume masks as DICOM RT Structure Sets (contours) referencing the source series"
    file_extensions = [".dcm"]

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        from potato.media.volume_masks import label_volume, source_datasets, to_rtstruct
        from potato.server_utils.schemas.volume_annotation import _labels
        files, warnings, not_dicom = [], [], []
        for scheme in _volume_schemes(context):
            names = _label_names(scheme)
            colors = {label["name"]: label.get("color") for label in _labels(scheme.get("labels"))}
            for record, item, annotation in _records(context, scheme):
                instance = str(record.get("instance_id"))
                try:
                    volume = _open(context, scheme, item, annotation)
                except Exception as exc:
                    warnings.append(f"{instance}: {exc}")
                    continue
                if volume.kind != "dicom":
                    not_dicom.append(instance)
                    continue
                stored_shape = annotation.get("shape")
                if stored_shape and list(stored_shape) != list(volume.shape):
                    warnings.append(f"{instance}: the annotation was drawn on a volume of "
                                    f"shape {stored_shape}, the series is now "
                                    f"{list(volume.shape)}; skipped")
                    continue
                masks = {name: label_volume(annotation, volume.shape, name) for name in names}
                if not any(mask.any() for mask in masks.values()):
                    continue
                try:
                    rtstruct = to_rtstruct(names, masks, volume, sources=source_datasets(volume),
                                           annotator=str(record.get("user_id")),
                                           label_colors=colors,
                                           series_description=f"Potato {scheme['name']}")
                except Exception as exc:
                    warnings.append(f"{instance}: the RTSTRUCT could not be built: {exc}")
                    continue
                folder = self._base(output_path, record)
                stem = f"{safe_path_part(instance)}__{safe_path_part(scheme['name'])}"
                path = os.path.join(folder, f"{stem}__rtstruct.dcm")
                rtstruct.save_as(path)
                files.append(path)
        if not_dicom:
            warnings.append(f"{len(set(not_dicom))} item(s) are not DICOM series, and an "
                            f"RTSTRUCT references DICOM images; use volume_nifti for them: "
                            f"{', '.join(sorted(set(not_dicom))[:10])}")
        return ExportResult(success=True, format_name=self.format_name, files_written=files,
                            warnings=warnings, stats={"num_files": len(files)})
