"""
``potato deid``: de-identify DICOM and NIfTI files before they reach Potato.

Potato expects de-identified data (see docs/annotation-types/science/
clinical_formats.md). This makes a de-identified copy of a directory tree:

    potato deid raw_scans/ media/ --key ../keys/deid_key.csv --report deid_report.json

**DICOM** takes the main steps of the DICOM PS3.15 Basic Application
Confidentiality Profile. It is not a validated implementation of the
profile, whose Annex E lists several hundred attributes; for regulated work,
use a validated tool (the RSNA Clinical Trial Processor, for example) and
treat this as a convenience.

* the identifying attributes Potato withholds from annotators
  (``volumes.IDENTIFYING_TAGS``) and the further patient, visit, procedure
  and personnel attributes in ``EXTRA_TAGS`` are removed, at any depth of
  the dataset (including OriginalAttributesSequence, which keeps old values);
  the type 2 ones a viewer or exporter needs to find (patient name and ID,
  study date, accession number) are kept but replaced: the patient name and
  ID with a pseudonym (``sub-001``, ``sub-002``, ... in sorted order of the
  original patient IDs), the others emptied;
* every person name (PN) is removed and every date and time (DA, DT, TM) is
  emptied, wherever they are and whether listed or not, as is
  TimezoneOffsetFromUTC; ``--keep-dates`` keeps all dates and times;
* other free text (LO, SH, LT, ST, UT, and AE titles) outside a few code
  fields is kept, because some of it is what annotators need (an RTSTRUCT's
  ROI names), and every value is listed under ``check_text`` in the report
  for a person to read before release;
* every private attribute is removed;
* every instance UID (study, series, SOP instance, frame of reference, and
  every reference to one, so an RTSTRUCT or SEG still points at its images)
  is replaced by a new UID derived from the original and ``--salt``. Class
  UIDs and transfer syntaxes are left alone;
* PatientIdentityRemoved is set to YES and DeidentificationMethod says what
  was done. No profile code (113100) is written, since that would claim the
  whole profile;
* files are written as ``<pseudonym>/<series>/<nnnn>.dcm``: original file
  and folder names often hold a name or a date, so none is kept.

What it cannot do: read the pixels. An image whose BurnedInAnnotation is YES
is not written. Ultrasound, secondary captures, scanned documents and other
modalities that often carry text in the image are written but listed under
``check_pixels`` in the report, to be looked at by a person.

**NIfTI** (``.nii``, ``.nii.gz``) is copied with its free-text header fields
(descrip, aux_file, intent_name, db_name) emptied, and **MGZ/MGH** with only
its voxels and affine (its footer can hold the commands that made it); its relative path is kept
and listed, since a file name can hold a name too. Faces are not removed:
deface structural MR first (pydeface, mri_deface).

Everything else (JSON sidecars, reports, spreadsheets) is not copied and is
listed under ``skipped``.

``--key`` writes the pseudonym table (pseudonym, original PatientID). It is
what re-identifies the data, so it must not go in the output tree, and this
refuses a path inside it.
"""

from __future__ import annotations

import argparse

import numpy as np
import csv
import json
import os
import secrets
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

#: Identifying attributes kept but replaced (type 2 in most IODs: a viewer
#: or an exporter expects them present).
_REPLACED = {"PatientName", "PatientID"}
_EMPTIED = {"PatientBirthDate", "PatientSex", "StudyDate", "StudyTime",
            "AccessionNumber", "StudyID", "ReferringPhysicianName"}
#: Further identifying attributes from the profile's Annex E, beyond the ones
#: volumes.IDENTIFYING_TAGS withholds from annotators. Not the whole annex.
EXTRA_TAGS = frozenset({
    "OriginalAttributesSequence", "ModifiedAttributesSequence", "ReferencedPatientSequence",
    "PatientInsurancePlanCodeSequence", "PatientReligiousPreference", "PatientState",
    "Allergies", "MedicalAlerts", "SpecialNeeds", "CurrentPatientLocation",
    "PatientTransportArrangements", "ResponsiblePerson", "ResponsibleOrganization",
    "AdmissionID", "IssuerOfAdmissionID", "ServiceEpisodeID", "VisitComments",
    "AdmittingDiagnosesDescription", "AdmittingDiagnosesCodeSequence",
    "RequestingService", "RequestedProcedureDescription", "RequestedProcedureID",
    "ScheduledProcedureStepDescription", "ScheduledPerformingPhysicianName",
    "PerformedProcedureStepID", "PerformedProcedureStepStartDate",
    "PerformedProcedureStepStartTime", "PerformedStationName", "PerformedLocation",
    "OperatorIdentificationSequence", "PhysiciansOfRecordIdentificationSequence",
    "PerformingPhysicianIdentificationSequence", "ReferringPhysicianIdentificationSequence",
    "PhysiciansReadingStudyIdentificationSequence", "InstitutionCodeSequence",
    "PersonIdentificationCodeSequence", "ContentCreatorName", "VerifyingObserverName",
    "VerifyingObserverSequence", "AuthorObserverSequence", "ParticipantSequence",
    "StudyComments", "AcquisitionComments", "FrameComments", "TextComments",
    "DerivationDescription", "DetectorID", "GantryID", "PatientBirthName",
    "PatientMotherBirthName", "InterpretationAuthor", "InterpretationRecorder",
    "InterpretationTranscriber", "InterpretationApproverSequence", "DistributionName",
    "DistributionAddress", "ConsultingPhysicianName", "PerformingPhysicianName",
    "RequestingPhysicianIdentificationSequence", "ScheduledStudyLocation",
    "ScheduledStudyLocationAETitle", "ReasonForStudy", "ReasonForTheRequestedProcedure",
    "ReasonForTheImagingServiceRequest", "PlacerOrderNumberImagingServiceRequest",
    "FillerOrderNumberImagingServiceRequest", "AcquisitionDeviceProcessingDescription",
    "ContributionDescription", "PatientAge", "PatientSize", "PatientWeight",
})

#: Removed wherever they appear, whatever their VR.
_ALWAYS_REMOVED = frozenset({"TimezoneOffsetFromUTC"})
#: Free-text value representations, reported under check_text.
_TEXT_VRS = frozenset({"LO", "SH", "LT", "ST", "UT", "AE"})
#: Free text that is a code, not something a site typed. Kept off the report
#: to cut noise; the list does not vouch that any other value is clean.
_STRUCTURAL_TEXT = frozenset({
    "CodeValue", "CodingSchemeDesignator", "CodingSchemeVersion", "CodeMeaning",
    "ContextIdentifier", "MappingResource", "ContextGroupVersion",
    "DeidentificationMethod", "PatientID", "ConversionType", "SpecificCharacterSet",
})

#: Modalities whose images often carry burned-in text the tag does not admit.
_PIXEL_RISK = {"US", "SC", "OT", "XC", "ES", "DOC", "SM"}
#: UIDs that name a kind of thing, not an instance: left as they are.
_CLASS_UID_SUFFIXES = ("ClassUID", "TransferSyntaxUID", "CodingSchemeUID",
                       "ImplementationClassUID", "SyntaxUID")


class DeidError(Exception):
    pass


def _is_dicom(path: Path) -> bool:
    try:
        with open(path, "rb") as handle:
            head = handle.read(132)
    except OSError:
        return False
    return len(head) == 132 and head[128:132] == b"DICM"


class Deidentifier:
    def __init__(self, salt: str, keep_dates: bool = False):
        self.salt = salt
        self.keep_dates = keep_dates
        self.pseudonyms: Dict[str, str] = {}
        self._uids: Dict[str, str] = {}
        self.text_found: List[Dict[str, str]] = []

    def uid(self, original: str) -> str:
        from pydicom.uid import generate_uid
        if original not in self._uids:
            self._uids[original] = str(generate_uid(entropy_srcs=[self.salt, str(original)]))
        return self._uids[original]

    def assign_pseudonyms(self, patient_ids: List[str]) -> None:
        for n, original in enumerate(sorted(set(patient_ids)), start=1):
            self.pseudonyms[original] = f"sub-{n:03d}"

    def clean(self, ds) -> None:
        """De-identify ``ds`` in place (and every nested dataset)."""
        from potato.media.volumes import IDENTIFYING_TAGS
        ds.remove_private_tags()
        pseudonym = self.pseudonyms.get(str(getattr(ds, "PatientID", "") or ""), "sub-000")
        self._walk(ds, IDENTIFYING_TAGS | EXTRA_TAGS, pseudonym, top=True)
        if getattr(ds, "file_meta", None) is not None and "MediaStorageSOPInstanceUID" in ds.file_meta:
            ds.file_meta.MediaStorageSOPInstanceUID = self.uid(
                str(ds.file_meta.MediaStorageSOPInstanceUID))
        ds.PatientIdentityRemoved = "YES"
        ds.DeidentificationMethod = (
            "Potato deid: identifying and private attributes removed, UIDs replaced"
            + ("; dates kept" if self.keep_dates else ""))[:64]
        if "DeidentificationMethodCodeSequence" in ds:
            del ds.DeidentificationMethodCodeSequence

    def _walk(self, ds, identifying, pseudonym: str, top: bool, path: str = "") -> None:
        for element in list(ds):
            keyword = element.keyword or str(element.tag)
            where = f"{path}{keyword}"
            if element.VR == "SQ":
                if keyword in identifying and keyword not in _REPLACED:
                    del ds[element.tag]
                    continue
                for item in element.value:
                    self._walk(item, identifying, pseudonym, top=False, path=f"{where} > ")
                continue
            if element.VR == "UI" and keyword and not keyword.endswith(_CLASS_UID_SUFFIXES):
                values = element.value if isinstance(element.value, list) else [element.value]
                mapped = [self.uid(str(v)) for v in values if v]
                element.value = mapped if isinstance(element.value, list) else (mapped[0] if mapped else "")
                continue
            if keyword in _REPLACED and top:
                element.value = pseudonym
                continue
            if element.VR in ("DA", "DT", "TM"):
                # Every date and time, wherever it is (StructureSetDate,
                # ReviewDate, InstanceCreationDate...): all kept under
                # --keep-dates, so they stay consistent with each other, or
                # all emptied.
                if not self.keep_dates:
                    element.value = ""
                continue
            if keyword in _EMPTIED and top:
                element.value = ""
                continue
            if keyword in identifying or keyword in _ALWAYS_REMOVED or element.VR == "PN":
                # A person name anywhere (ReviewerName, an observer in a
                # nested sequence) is removed, listed or not.
                del ds[element.tag]
                continue
            if element.VR in _TEXT_VRS and keyword not in _STRUCTURAL_TEXT and element.value:
                # Free text can hold a name ("Jane tumour" as an ROIName), but
                # some of it is the label the annotator needs: reported, not
                # removed.
                values = element.value if isinstance(element.value, list) else [element.value]
                for value in values:
                    if str(value).strip():
                        self.text_found.append({"keyword": where, "value": str(value)[:200]})


def _clean_nifti(source: Path, target: Path) -> None:
    import nibabel as nib
    image = nib.load(str(source))
    target.parent.mkdir(parents=True, exist_ok=True)
    if str(source).lower().endswith((".mgz", ".mgh")):
        # An MGH footer can hold the command lines that made the file, which
        # name the subject's directory: keep only the voxels and the affine.
        nib.save(nib.MGHImage(np.asanyarray(image.dataobj), image.affine), str(target))
        return
    header = image.header.copy()
    for field in ("descrip", "aux_file", "intent_name", "db_name"):
        if field in header:
            header[field] = b""
    target.parent.mkdir(parents=True, exist_ok=True)
    nib.save(type(image)(image.dataobj, image.affine, header), str(target))


def deidentify_tree(source: str, output: str, *, salt: Optional[str] = None,
                    keep_dates: bool = False, key: Optional[str] = None) -> Dict[str, Any]:
    """De-identify ``source`` into ``output``. Returns the report."""
    import pydicom
    src, out = Path(source).resolve(), Path(output).resolve()
    if not src.is_dir():
        raise DeidError(f"{source} is not a directory")
    if out == src or src in out.parents:
        raise DeidError("the output must not be inside the input")
    if key:
        key_path = Path(key).resolve()
        if key_path == out or out in key_path.parents:
            raise DeidError("the key file re-identifies the data: write it outside the output "
                            "directory")
    files = sorted(p for p in src.rglob("*") if p.is_file())
    dicoms = [p for p in files if _is_dicom(p)]
    tool = Deidentifier(salt or secrets.token_hex(16), keep_dates)
    headers = {}
    for path in dicoms:
        headers[path] = pydicom.dcmread(str(path), stop_before_pixels=True)
    tool.assign_pseudonyms([str(getattr(h, "PatientID", "") or "") for h in headers.values()])
    report: Dict[str, Any] = {"written": 0, "refused_burned_in": [], "check_pixels": [],
                              "nifti_paths_kept": [], "skipped": [], "check_text": [],
                              "method": "identifying and private attributes removed, UIDs "
                                        "replaced; not a validated PS3.15 implementation",
                              "keep_dates": keep_dates}
    # Instances numbered within their new series, in instance-number order.
    order = sorted(dicoms, key=lambda p: (str(getattr(headers[p], "SeriesInstanceUID", "")),
                                          int(getattr(headers[p], "InstanceNumber", 0) or 0),
                                          str(p)))
    counters: Dict[str, int] = {}
    for path in order:
        header = headers[path]
        relative = str(path.relative_to(src))
        if str(getattr(header, "BurnedInAnnotation", "")).upper() == "YES":
            report["refused_burned_in"].append(relative)
            continue
        ds = pydicom.dcmread(str(path))
        modality = str(getattr(ds, "Modality", "") or "").upper()
        image_type = [str(v).upper() for v in (getattr(ds, "ImageType", None) or [])]
        series = str(getattr(ds, "SeriesInstanceUID", "") or "no-series")
        tool.text_found = []
        tool.clean(ds)
        pseudonym = str(ds.PatientID or "sub-000")
        series_dir = tool.uid(series).rsplit(".", 1)[-1][-8:] if series != "no-series" else "series"
        n = counters[series] = counters.get(series, 0) + 1
        target = out / pseudonym / series_dir / f"{n:04d}.dcm"
        target.parent.mkdir(parents=True, exist_ok=True)
        ds.save_as(str(target))
        report["written"] += 1
        for found in tool.text_found:
            report["check_text"].append({"file": str(target.relative_to(out)), **found})
        if modality in _PIXEL_RISK or "SECONDARY" in image_type:
            report["check_pixels"].append(str(target.relative_to(out)))
    for path in files:
        if path in headers:
            continue
        relative = path.relative_to(src)
        if str(path).lower().endswith((".nii", ".nii.gz", ".mgz", ".mgh")):
            _clean_nifti(path, out / relative)
            report["nifti_paths_kept"].append(str(relative))
            report["written"] += 1
        else:
            report["skipped"].append(str(relative))
    if key:
        Path(key).parent.mkdir(parents=True, exist_ok=True)
        with open(key, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["pseudonym", "original_patient_id"])
            for original, pseudonym in sorted(tool.pseudonyms.items(), key=lambda kv: kv[1]):
                writer.writerow([pseudonym, original])
    report["patients"] = len(tool.pseudonyms)
    return report


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="potato deid",
        description="Make a de-identified copy of a directory of DICOM and NIfTI files: "
                    "identifying and private DICOM attributes removed, UIDs replaced, NIfTI "
                    "text fields emptied. Not a validated PS3.15 implementation, and pixels "
                    "are not checked: see the report.")
    parser.add_argument("source", help="directory to read")
    parser.add_argument("output", help="directory to write (must not be inside the source)")
    parser.add_argument("--key", help="write the pseudonym table here (outside the output); "
                                      "it re-identifies the data, so keep it secure")
    parser.add_argument("--salt", help="secret for the new UIDs; the same salt gives the same "
                                       "UIDs on a later run (random when not given)")
    parser.add_argument("--keep-dates", action="store_true",
                        help="keep dates and times (retain longitudinal temporal information)")
    parser.add_argument("--report", help="write the report as JSON here")
    args = parser.parse_args(argv)
    try:
        report = deidentify_tree(args.source, args.output, salt=args.salt,
                                 keep_dates=args.keep_dates, key=args.key)
    except (DeidError, ImportError) as exc:
        print(f"potato deid: {exc}", file=sys.stderr)
        return 2
    text = json.dumps(report, indent=2)
    if args.report:
        Path(args.report).write_text(text, encoding="utf-8")
    print(f"Wrote {report['written']} file(s) for {report['patients']} patient(s).")
    if report["refused_burned_in"]:
        print(f"Not written, BurnedInAnnotation YES: {len(report['refused_burned_in'])}")
    if report["check_pixels"]:
        print(f"Look at the pixels of {len(report['check_pixels'])} image(s) for burned-in text "
              f"(listed in the report).")
    if report["check_text"]:
        print(f"Read {len(report['check_text'])} free-text value(s) for names before release "
              f"(check_text in the report).")
    if report["skipped"]:
        print(f"Not copied (not DICOM or NIfTI): {len(report['skipped'])}")
    if not args.report:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
