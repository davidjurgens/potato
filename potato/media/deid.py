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

Pixels. An image whose BurnedInAnnotation is YES is not written.
Ultrasound, secondary captures, scanned documents and other modalities that
often carry text in the image are written but listed under ``check_pixels``
in the report, to be looked at by a person.

``--ocr`` also reads the pixels of every DICOM image with Presidio's image
analyzer (``presidio-image-redactor``: Tesseract OCR, then Presidio's PII
recognizers). Each frame is turned into an 8-bit greyscale image the way a
viewer would show it: the modality LUT (rescale slope and intercept), then
the file's first window if it has one, inverted for MONOCHROME1, and the full
range of values as a second view, since text can sit outside the window.
Colour images are read as RGB. An image whose longer side is under 1000
pixels is enlarged up to three times, because Tesseract misses small overlay
text.
An image in which it finds identifying text is not written; it is listed
under ``refused_text_in_pixels`` with the entity types, scores and boxes
(in the image's own pixel coordinates) of the first frame that had any, and
never the recognised text, which is the PHI itself. An image whose pixels
cannot be decoded or read is not written either (``refused_ocr_failed``).
OCR that finds nothing is not proof, so ``check_pixels`` is listed as
before. Presidio and the Tesseract binary are needed only with ``--ocr``,
and checked before anything is written.

**NIfTI** (``.nii``, ``.nii.gz``) is copied with its free-text header fields
(descrip, aux_file, intent_name, db_name) emptied, and **MGZ/MGH** with only
its voxels and affine (its footer can hold the commands that made it); its
relative path is kept and listed, since a file name can hold a name too.

**NRRD, MetaImage, Analyze 7.5 and MINC** files (``.nrrd``, ``.nhdr``,
``.mha``, ``.mhd``, ``.hdr``, ``.img``, ``.mnc``) are not written: their headers
hold free text this tool does not scrub (NRRD key/value pairs, MINC
attributes, an Analyze description). Each is listed under
``refused_volume_format`` with the reason; convert them to NIfTI first and
run this again. Data files beside a NRRD or MetaImage header (``.raw``,
``.zraw``) are listed under ``skipped``, as other files are.

``--scan-text`` reads every free-text value (the ones ``check_text`` lists)
with Presidio's text analyzer. A value with a finding scoring at least
``--text-min-score`` (default 0.5) is emptied in the written file and listed
under ``text_removed`` with its attribute and the entity types and scores,
never the value. With ``--keep-dates``, date findings are ignored. A value the
analyzer fails on is emptied too. Values with no finding stay listed under
``check_text``: a scan that finds nothing is not proof. Code text
(CodeMeaning, CodeValue and the like, which ``check_text`` leaves out) is
scanned too. ``--text-allow FILE`` lists values never to remove (the
analyzers take eponyms such as "Wilms tumor" for names), and
``--removed-text FILE`` writes the removed values themselves, outside the
input and output, so a person can review them and put back what was wrong.

``--privacy-filter`` adds the OpenAI Privacy Filter (``openai/privacy-filter``,
Apache-2.0, a local token-classification model; about 2.8 GB, downloaded from
Hugging Face on first use) to the analyzer's recognizers, for ``--ocr`` and
``--scan-text`` both. Its entity types are reported in capitals
(``PRIVATE_PERSON``, ``PRIVATE_DATE``, ``ACCOUNT_NUMBER``...).

Faces are not removed unless ``--deface`` names a command to do it, such as
``--deface "pydeface {in} --outfile {out}"``. The command is split like a
shell line, with ``{in}`` and ``{out}`` as whole arguments, and run without a
shell on a header-scrubbed copy in a temporary directory, never on the
source; its output is scrubbed again (a defacer can write its own header
text) before it reaches the output tree. ``--deface-match REGEX`` limits it
to the relative paths the expression matches (default: every NIfTI and MGZ
file). A file whose command fails, times out (``--deface-timeout``) or
writes no readable image is not written, and is listed under
``refused_deface_failed`` with the exit code and the end of its stderr.
DICOM series cannot be defaced this way: with ``--deface``, MR and CT series
(a head CT shows the face too) are written as before and listed under
``dicom_not_defaced`` with their modality, to be converted (dcm2niix) and
defaced first.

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
import math
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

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
#: Free-text value representations, reported under check_text. UC and UR
#: (unlimited characters, URIs) hold free text too: PotentialReasonsForProcedure,
#: ContactURI.
_TEXT_VRS = frozenset({"LO", "SH", "LT", "ST", "UT", "AE", "UC", "UR"})
#: Free text that is a code, not something a site typed. Kept off the report
#: to cut noise; the list does not vouch that any other value is clean.
_STRUCTURAL_TEXT = frozenset({
    "CodeValue", "CodingSchemeDesignator", "CodingSchemeVersion", "CodeMeaning",
    "ContextIdentifier", "MappingResource", "ContextGroupVersion",
    "DeidentificationMethod", "PatientID", "ConversionType", "SpecificCharacterSet",
})
#: Of those, the ones --scan-text still leaves alone: written by this tool,
#: or the pseudonym.
_UNSCANNED_TEXT = frozenset({"DeidentificationMethod", "PatientID", "SpecificCharacterSet"})

#: Modalities whose series can show a face, listed under dicom_not_defaced
#: when --deface is given.
_FACE_MODALITIES = ("MR", "CT")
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
    def __init__(self, salt: str, keep_dates: bool = False, text_scanner=None):
        self.salt = salt
        self.keep_dates = keep_dates
        self.text_scanner = text_scanner
        self.pseudonyms: Dict[str, str] = {}
        self._uids: Dict[str, str] = {}
        self.text_found: List[Dict[str, str]] = []
        self.text_removed: List[Dict[str, Any]] = []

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
            structural = keyword in _STRUCTURAL_TEXT
            if structural and (self.text_scanner is None or keyword in _UNSCANNED_TEXT):
                continue
            if element.VR in _TEXT_VRS and element.value:
                # Free text can hold a name ("Jane tumour" as an ROIName), but
                # some of it is the label the annotator needs: reported, not
                # removed, unless --scan-text finds identifying text in it.
                # Code text (a local CodeMeaning can say "contoured by ...")
                # is scanned under --scan-text but kept off check_text.
                multi = _is_multi(element.value)
                values = list(element.value) if multi else [element.value]
                kept = []
                for value in values:
                    text = str(value)
                    findings = (self.text_scanner(text)
                                if self.text_scanner is not None and text.strip() else None)
                    if findings:
                        self.text_removed.append({"keyword": where, "findings": findings,
                                                  "_value": text})
                        continue
                    kept.append(value)
                    if text.strip() and not structural:
                        self.text_found.append({"keyword": where, "value": text[:200]})
                if len(kept) != len(values):
                    element.value = kept if multi else ""


def _private_file(path, newline=None):
    """Open ``path`` for writing, readable by its owner only (0600): the key,
    the removed text and the report (whose check_text quotes kept values) can
    all re-identify the data."""
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.chmod(str(path), 0o600)      # an existing file keeps its old mode otherwise
    except OSError:
        pass
    return os.fdopen(fd, "w", newline=newline, encoding="utf-8")


def _is_multi(value) -> bool:
    return isinstance(value, (list, tuple)) or type(value).__name__ == "MultiValue"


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


_NIFTI_SUFFIXES = (".nii.gz", ".nii", ".mgz", ".mgh")

#: Volume formats Potato reads whose headers can carry free text that this
#: tool does not scrub: refused, never copied.
_UNSCRUBBED_VOLUME_SUFFIXES = (".nrrd", ".nhdr", ".mha", ".mhd", ".hdr", ".hdr.gz", ".img",
                               ".img.gz", ".mnc")
_UNSCRUBBED_REASON = ("its header can hold free text (patient details) that potato deid does "
                      "not scrub; convert it to NIfTI and run potato deid on that")


def _nifti_suffix(path: Path) -> str:
    name = path.name.lower()
    return next(s for s in _NIFTI_SUFFIXES if name.endswith(s))


# --- Text in the pixels (--ocr) ---------------------------------------------

OCR_INSTALL_HINT = ("--ocr needs presidio-image-redactor and the Tesseract binary: "
                    "pip install 'potato-annotation[deid-ocr]', then install Tesseract "
                    "(brew install tesseract, or apt-get install tesseract-ocr)")
#: Shorter sides are enlarged to about this many pixels for OCR.
_OCR_MIN_SIDE = 1000
_OCR_MAX_SCALE = 3
_PIXEL_ELEMENTS = ("PixelData", "FloatPixelData", "DoubleFloatPixelData")


TEXT_INSTALL_HINT = ("--scan-text needs Presidio's analyzer: pip install "
                     "'potato-annotation[deid-text]'")
PF_MODEL = "openai/privacy-filter"
PF_INSTALL_HINT = ("--privacy-filter needs Presidio's analyzer, transformers 5.6 or later and "
                   "torch: pip install 'potato-annotation[deid-pf]'. The model (about 2.8 GB) "
                   "is downloaded from Hugging Face on first use")
#: Entity types that are dates, ignored by --scan-text under --keep-dates.
_DATE_ENTITIES = frozenset({"DATE_TIME", "PRIVATE_DATE"})


def privacy_filter_spans(pipe, text: str) -> List[Tuple[str, int, int, float]]:
    """``(ENTITY, start, end, score)`` from the Privacy Filter's token
    classification of ``text``. Neighbouring pieces of one entity (the
    pipeline splits "Alice Johnson" at the space) are joined, keeping the
    highest score."""
    spans: List[Tuple[str, int, int, float]] = []
    if not text or not text.strip():
        return spans        # the model raises on empty input (OCR of a blank image)
    for item in pipe(text) or []:
        group = str(item.get("entity_group") or item.get("entity") or "")
        group = group.split("-", 1)[-1] if group[:2] in ("B-", "I-", "E-", "S-") else group
        if not group or group.upper() == "O":
            continue
        entity, start, end = group.upper(), int(item["start"]), int(item["end"])
        score = float(item.get("score") or 0.0)
        if spans and spans[-1][0] == entity and not text[spans[-1][2]:start].strip():
            last = spans[-1]
            spans[-1] = (entity, last[1], end, max(last[3], score))
        else:
            spans.append((entity, start, end, score))
    return spans


class _QuietPresidio:
    """Presidio warns, at every start, that its Spanish, Italian and Polish
    recognizers are not loaded for English. Raised to errors while it starts."""

    def __enter__(self):
        import logging
        self.logger = logging.getLogger("presidio-analyzer")
        self.level = self.logger.level
        self.logger.setLevel(logging.ERROR)

    def __exit__(self, *exc):
        self.logger.setLevel(self.level)
        return False


def _torch_device():
    try:
        import torch
        if torch.cuda.is_available():
            return 0
        if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            return "mps"
    except Exception:  # noqa: BLE001 - CPU then
        pass
    return -1


def privacy_filter_recognizer(model: str = PF_MODEL, pipe=None):
    """A Presidio recognizer running the OpenAI Privacy Filter. ``pipe`` (a
    transformers token-classification pipeline, or anything called the same
    way) is built from ``model`` when not given."""
    try:
        from presidio_analyzer import EntityRecognizer, RecognizerResult
    except ImportError as exc:
        raise DeidError(f"{PF_INSTALL_HINT} ({exc})") from exc
    if pipe is None:
        try:
            import transformers
            from transformers import pipeline
        except ImportError as exc:
            raise DeidError(f"{PF_INSTALL_HINT} ({exc})") from exc
        major_minor = tuple(int(x) for x in re.findall(r"\d+", transformers.__version__)[:2])
        if major_minor < (5, 6):
            raise DeidError(f"{PF_INSTALL_HINT} (transformers {transformers.__version__} "
                            f"is installed)")
        try:
            pipe = pipeline("token-classification", model=model,
                            aggregation_strategy="simple", device=_torch_device())
        except Exception as exc:  # noqa: BLE001 - no network, no disk, a bad name
            raise DeidError(f"could not load the Privacy Filter ({model}): "
                            f"{type(exc).__name__}: {str(exc)[:200]}") from exc
    entities = ["ACCOUNT_NUMBER", "PRIVATE_ADDRESS", "PRIVATE_DATE", "PRIVATE_EMAIL",
                "PRIVATE_PERSON", "PRIVATE_PHONE", "PRIVATE_URL", "SECRET"]

    class PrivacyFilterRecognizer(EntityRecognizer):
        def __init__(self):
            super().__init__(supported_entities=entities, name="OpenAIPrivacyFilter",
                             supported_language="en")

        def load(self) -> None:
            pass

        def analyze(self, text, entities=None, nlp_artifacts=None):
            return [RecognizerResult(entity_type=e, start=a, end=b, score=p)
                    for e, a, b, p in privacy_filter_spans(pipe, text)
                    if not entities or e in entities]

    return PrivacyFilterRecognizer()


def pii_analyzer(privacy_filter: bool = False, pipe=None):
    """Presidio's AnalyzerEngine, with the Privacy Filter added when asked."""
    if privacy_filter:
        recognizer = privacy_filter_recognizer(pipe=pipe)
    try:
        from presidio_analyzer import AnalyzerEngine
    except ImportError as exc:
        raise DeidError(f"{TEXT_INSTALL_HINT} ({exc})") from exc
    try:
        with _QuietPresidio():
            analyzer = AnalyzerEngine()
    except Exception as exc:  # noqa: BLE001 - usually the spaCy model is missing
        raise DeidError(f"Presidio's analyzer did not start (it needs the spaCy model "
                        f"en_core_web_lg): {type(exc).__name__}: {str(exc)[:200]}") from exc
    if privacy_filter:
        analyzer.registry.add_recognizer(recognizer)
    return analyzer


class TextScanner:
    """Findings for one free-text value: ``[{entity_type, score}]`` at or
    above ``min_score``, memoized per value (a series description repeats in
    every file). An analyzer error is a finding too, so the value is removed
    rather than kept unread. A value on the ``allow`` list (compared after
    stripping spaces) is never removed: the analyzers take eponyms such as
    "Wilms tumor" for names."""

    def __init__(self, analyzer, min_score: float = 0.5, keep_dates: bool = False,
                 allow=None):
        self.analyzer, self.min_score, self.keep_dates = analyzer, float(min_score), keep_dates
        self.allow = {str(v).strip() for v in (allow or ()) if str(v).strip()}
        self._memo: Dict[str, List[Dict[str, Any]]] = {}

    def __call__(self, text: str) -> List[Dict[str, Any]]:
        if text.strip() in self.allow:
            return []
        if text not in self._memo:
            self._memo[text] = self._scan(text)
        return self._memo[text]

    def _scan(self, text: str) -> List[Dict[str, Any]]:
        try:
            results = self.analyzer.analyze(text=text, language="en") or []
        except Exception as exc:  # noqa: BLE001
            # Only the type: the message could quote the text.
            return [{"entity_type": "SCAN_FAILED", "error": type(exc).__name__}]
        best: Dict[str, float] = {}
        for r in results:
            entity = str(getattr(r, "entity_type", ""))
            score = float(getattr(r, "score", 0.0) or 0.0)
            if score < self.min_score or (self.keep_dates and entity in _DATE_ENTITIES):
                continue
            best[entity] = max(best.get(entity, 0.0), score)
        return [{"entity_type": e, "score": round(p, 3)} for e, p in sorted(best.items())]


def presidio_engine(analyzer=None):
    """Presidio's ImageAnalyzerEngine: Tesseract OCR, then the PII analyzer
    (``analyzer``, or Presidio's default one).

    Raises DeidError with an install hint when the package or the Tesseract
    binary is missing. The analyzer loads a spaCy model (en_core_web_lg),
    which Presidio downloads on first use if it is not installed."""
    try:
        import pytesseract
        from presidio_image_redactor import ImageAnalyzerEngine
    except ImportError as exc:
        raise DeidError(f"{OCR_INSTALL_HINT} ({exc})") from exc
    try:
        pytesseract.get_tesseract_version()
    except Exception as exc:    # pytesseract.TesseractNotFoundError, or a broken binary
        raise DeidError(f"{OCR_INSTALL_HINT} (Tesseract not found: {exc})") from exc
    if analyzer is not None:
        return ImageAnalyzerEngine(analyzer_engine=analyzer)
    with _QuietPresidio():
        return ImageAnalyzerEngine()


def _to_uint8(values: np.ndarray, lo: float, hi: float) -> np.ndarray:
    if not math.isfinite(lo) or not math.isfinite(hi) or hi <= lo:
        return np.zeros(values.shape, np.uint8)
    scaled = (values.astype(np.float64) - lo) / (hi - lo)
    return (np.clip(scaled, 0.0, 1.0) * 255.0).round().astype(np.uint8)


def _first_number(value) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (list, tuple)) or type(value).__name__ == "MultiValue":
        value = value[0] if len(value) else None
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _frame_views(ds, frame: np.ndarray) -> List[np.ndarray]:
    """The 8-bit images OCR should read for one frame: greyscale (2-D) or RGB."""
    try:
        from pydicom.pixels import apply_color_lut, apply_modality_lut, convert_color_space
    except ImportError:     # pydicom 2.x
        from pydicom.pixel_data_handlers.util import (apply_color_lut, apply_modality_lut,
                                                      convert_color_space)
    photometric = str(getattr(ds, "PhotometricInterpretation", "") or "").upper()
    if photometric == "PALETTE COLOR":
        frame = apply_color_lut(frame, ds)
    if frame.ndim == 3:
        # pydicom 3 already converts YBR to RGB when decoding; 2.x did not
        # for uncompressed data.
        import pydicom
        if photometric.startswith("YBR") and int(pydicom.__version__.split(".")[0]) < 3:
            frame = convert_color_space(frame, photometric, "RGB")
        if frame.dtype == np.uint8:
            return [frame]
        return [_to_uint8(frame, float(frame.min()), float(frame.max()))]
    values = apply_modality_lut(frame, ds).astype(np.float64)
    views = []
    center = _first_number(getattr(ds, "WindowCenter", None))
    width = _first_number(getattr(ds, "WindowWidth", None))
    if center is not None and width is not None and width > 0:
        views.append(_to_uint8(values, center - width / 2.0, center + width / 2.0))
    views.append(_to_uint8(values, float(values.min()), float(values.max())))
    if photometric == "MONOCHROME1":
        views = [255 - v for v in views]
    return views


def _pixel_views(ds) -> Iterator[Tuple[int, Any, float]]:
    """(frame index, 8-bit PIL image, scale) for every view of every frame."""
    from PIL import Image
    pixels = ds.pixel_array
    frames = int(getattr(ds, "NumberOfFrames", 1) or 1)
    if frames == 1:
        pixels = pixels[np.newaxis]
    for index, frame in enumerate(pixels):
        for view in _frame_views(ds, frame):
            image = Image.fromarray(np.ascontiguousarray(view), "RGB" if view.ndim == 3 else "L")
            longest = max(image.size)
            scale = 1 if longest >= _OCR_MIN_SIDE else min(
                _OCR_MAX_SCALE, math.ceil(_OCR_MIN_SIDE / max(longest, 1)))
            if scale > 1:
                image = image.resize((image.width * scale, image.height * scale),
                                     Image.BICUBIC)
            yield index, image, float(scale)


def _finding(result, frame: int, scale: float) -> Dict[str, Any]:
    """Entity type, score and box of one analyzer result. Only these fields
    are copied: the recognised text never reaches the report."""
    def get(name):
        return result.get(name) if isinstance(result, dict) else getattr(result, name, None)
    box = {k: int(round(float(get(k) or 0) / scale)) for k in ("left", "top", "width", "height")}
    return {"frame": frame, "entity_type": str(get("entity_type")),
            "score": round(float(get("score") or 0.0), 3), "box": box}


def _scan_pixels(ds, engine) -> Tuple[List[Dict[str, Any]], int]:
    """OCR every frame until one has identifying text. Returns the findings of
    that frame (empty when none had any) and the number of frames read."""
    findings: List[Dict[str, Any]] = []
    frames_read, current = 0, None
    for frame, image, scale in _pixel_views(ds):
        if frame != current:
            if findings:
                break
            current, frames_read = frame, frames_read + 1
        elif findings:
            continue        # another view of this frame already found some
        try:
            results = engine.analyze(image) or []
        except Exception as exc:
            # Only the exception's type: its message could quote what it read.
            raise _OcrEngineError(type(exc).__name__) from exc
        findings = [_finding(r, frame, scale) for r in results]
    return findings, frames_read


class _OcrEngineError(Exception):
    pass


# --- Defacing (--deface) ------------------------------------------------------

def _tail(data, limit: int = 400, scrub: str = "") -> str:
    text = (data or b"").decode("utf-8", "replace") if isinstance(data, bytes) else str(data or "")
    if scrub:
        text = text.replace(scrub, "<tmp>")
    return text.strip()[-limit:]


class Defacer:
    """Runs a user's defacing command on a scrubbed copy of a NIfTI/MGZ file."""

    def __init__(self, template: str, match: Optional[str] = None, timeout: float = 900.0):
        try:
            argv = shlex.split(template)
        except ValueError as exc:
            raise DeidError(f"--deface: cannot split the command: {exc}") from exc
        if not argv:
            raise DeidError("--deface: the command is empty")
        for arg in argv:
            if arg not in ("{in}", "{out}") and ("{in}" in arg or "{out}" in arg):
                raise DeidError(f"--deface: {{in}} and {{out}} must be whole arguments, not part "
                                f"of {arg!r}")
        if "{in}" not in argv or "{out}" not in argv:
            raise DeidError("--deface: the command must contain {in} and {out}, e.g. "
                            "\"pydeface {in} --outfile {out}\"")
        if argv[0] in ("{in}", "{out}"):
            raise DeidError("--deface: the command must start with a program")
        if shutil.which(argv[0]) is None:
            raise DeidError(f"--deface: {argv[0]} not found")
        try:
            self.match = re.compile(match) if match else None
        except re.error as exc:
            raise DeidError(f"--deface-match: not a regular expression: {exc}") from exc
        if not timeout or timeout <= 0:
            raise DeidError("--deface-timeout must be positive")
        self.argv, self.timeout = argv, float(timeout)
        self.tool = os.path.basename(argv[0])

    def applies_to(self, relative: str) -> bool:
        return self.match is None or self.match.search(relative) is not None

    def apply(self, source: Path, target: Path) -> Optional[Dict[str, Any]]:
        """Deface ``source`` into ``target``. Returns None, or why it failed
        (and then ``target`` is not written)."""
        suffix = _nifti_suffix(source)
        with tempfile.TemporaryDirectory(prefix="potato-deid-") as tmp:
            scrubbed, defaced = Path(tmp) / f"input{suffix}", Path(tmp) / f"defaced{suffix}"
            _clean_nifti(source, scrubbed)
            argv = [str(scrubbed) if a == "{in}" else str(defaced) if a == "{out}" else a
                    for a in self.argv]
            try:
                # Its own session, so a timeout kills what it started too
                # (pydeface runs FSL's flirt).
                proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                        start_new_session=os.name == "posix")
            except OSError as exc:
                return {"reason": f"could not run {self.tool}: {exc.strerror or exc}"}
            try:
                _out, err = proc.communicate(timeout=self.timeout)
            except subprocess.TimeoutExpired:
                if os.name == "posix":
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except OSError:
                        proc.kill()
                else:
                    proc.kill()
                _out, err = proc.communicate()
                return {"reason": f"timed out after {self.timeout:g} s",
                        "stderr_tail": _tail(err, scrub=tmp)}
            if proc.returncode != 0:
                return {"reason": "the command failed", "exit_code": proc.returncode,
                        "stderr_tail": _tail(err, scrub=tmp)}
            if not defaced.is_file() or defaced.stat().st_size == 0:
                return {"reason": "the command wrote no output", "exit_code": 0,
                        "stderr_tail": _tail(err, scrub=tmp)}
            try:
                # Scrubbed again: a defacer can write its own header text.
                _clean_nifti(defaced, target)
            except Exception as exc:
                if target.exists():
                    target.unlink()
                return {"reason": f"the output is not a readable image ({type(exc).__name__})",
                        "exit_code": 0, "stderr_tail": _tail(err, scrub=tmp)}
        return None


def deidentify_tree(source: str, output: str, *, salt: Optional[str] = None,
                    keep_dates: bool = False, key: Optional[str] = None,
                    ocr: bool = False, ocr_engine: Any = None,
                    deface: Optional[str] = None, deface_match: Optional[str] = None,
                    deface_timeout: float = 900.0, scan_text: bool = False,
                    text_analyzer: Any = None, text_min_score: float = 0.5,
                    privacy_filter: bool = False, text_allow: Optional[List[str]] = None,
                    removed_text: Optional[str] = None) -> Dict[str, Any]:
    """De-identify ``source`` into ``output``. Returns the report.

    ``ocr`` reads every DICOM image's pixels with ``ocr_engine`` (anything
    with Presidio's ``analyze(PIL image) -> results`` method; Presidio's
    ImageAnalyzerEngine when not given). Passing an engine turns OCR on.
    ``deface`` is a command template with ``{in}`` and ``{out}``.
    ``scan_text`` reads free-text values with ``text_analyzer`` (anything
    with Presidio's ``analyze(text=, language=) -> results``; Presidio's
    AnalyzerEngine when not given, with the Privacy Filter added under
    ``privacy_filter``). Passing an analyzer turns the scan on. Values in
    ``text_allow`` are never removed; ``removed_text`` names a JSON file,
    outside the output, that gets the removed values themselves."""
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
    if removed_text:
        removed_path = Path(removed_text).resolve()
        if removed_path == out or out in removed_path.parents or src in removed_path.parents:
            raise DeidError("--removed-text holds the identifying text itself: write it outside "
                            "the input and output directories")
        if key and removed_path == Path(key).resolve():
            raise DeidError("--removed-text and --key name the same file: the removed values "
                            "would overwrite the pseudonym table")
    # Checked before anything is written.
    defacer = Defacer(deface, deface_match, deface_timeout) if deface else None
    if deface_match and not deface:
        raise DeidError("--deface-match needs --deface")
    if text_analyzer is not None:
        scan_text = True
    if ocr_engine is not None:
        ocr = True
    if privacy_filter and not (ocr or scan_text):
        raise DeidError("--privacy-filter is used by --ocr and --scan-text: give one of them")
    if (text_allow or removed_text) and not scan_text:
        raise DeidError("--text-allow and --removed-text need --scan-text")
    if not 0.0 <= float(text_min_score) <= 1.0:
        raise DeidError("--text-min-score must be from 0 to 1")
    builds_text = scan_text and text_analyzer is None
    builds_ocr = ocr and ocr_engine is None
    if privacy_filter and not (builds_text or builds_ocr):
        raise DeidError("privacy_filter has no effect when ocr_engine and text_analyzer are "
                        "both given")
    analyzer = None
    if builds_text or (privacy_filter and builds_ocr):
        analyzer = pii_analyzer(privacy_filter=privacy_filter)
    if builds_text:
        text_analyzer = analyzer
    if builds_ocr:
        ocr_engine = presidio_engine(analyzer if privacy_filter else None)
    files = sorted(p for p in src.rglob("*") if p.is_file())
    dicoms = [p for p in files if _is_dicom(p)]
    scanner = (TextScanner(text_analyzer, text_min_score, keep_dates, text_allow)
               if scan_text else None)
    removed_values: List[Dict[str, Any]] = []
    tool = Deidentifier(salt or secrets.token_hex(16), keep_dates, scanner)
    headers = {}
    for path in dicoms:
        headers[path] = pydicom.dcmread(str(path), stop_before_pixels=True)
    tool.assign_pseudonyms([str(getattr(h, "PatientID", "") or "") for h in headers.values()])
    report: Dict[str, Any] = {"written": 0, "refused_burned_in": [], "check_pixels": [],
                              "nifti_paths_kept": [], "skipped": [], "check_text": [],
                              "refused_volume_format": [],
                              "method": "identifying and private attributes removed, UIDs "
                                        "replaced; not a validated PS3.15 implementation",
                              "keep_dates": keep_dates, "ocr": {"ran": False},
                              "text_scan": {"ran": False}}
    if scan_text:
        report["text_scan"] = {"ran": True, "analyzer": type(text_analyzer).__name__,
                               "privacy_filter": bool(privacy_filter and builds_text),
                               "min_score": float(text_min_score),
                               "allowed_values": len(scanner.allow),
                               "note": "a scan that finds nothing is not proof: read "
                                       "check_text"}
        report["text_removed"] = []
    if privacy_filter:
        report["privacy_filter"] = {"model": PF_MODEL, "text": builds_text, "ocr": builds_ocr}
    if ocr:
        report["ocr"] = {"ran": True, "engine": type(ocr_engine).__name__, "images_read": 0,
                         "frames_read": 0,
                         "note": "OCR that finds nothing is not proof: look at check_pixels"}
        report["refused_text_in_pixels"] = []
        report["refused_ocr_failed"] = []
    face_series: Dict[str, str] = {}
    if defacer:
        report.update({"deface_tool": defacer.tool, "defaced": [], "refused_deface_failed": [],
                       "deface_not_matched": [], "dicom_not_defaced": []})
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
        if ocr and any(name in ds for name in _PIXEL_ELEMENTS):
            try:
                findings, frames = _scan_pixels(ds, ocr_engine)
            except _OcrEngineError as exc:
                report["refused_ocr_failed"].append({"file": relative,
                                                     "error": f"OCR engine raised {exc}"})
                continue
            except Exception as exc:
                report["refused_ocr_failed"].append({
                    "file": relative,
                    "error": f"pixels not decoded: {type(exc).__name__}: {str(exc)[:200]}"})
                continue
            report["ocr"]["images_read"] += 1
            report["ocr"]["frames_read"] += frames
            if findings:
                report["refused_text_in_pixels"].append({"file": relative, "findings": findings})
                continue
        series = str(getattr(ds, "SeriesInstanceUID", "") or "no-series")
        tool.text_found, tool.text_removed = [], []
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
        for removed in tool.text_removed:
            entry = {"file": str(target.relative_to(out)),
                     **{k: v for k, v in removed.items() if k != "_value"}}
            report["text_removed"].append(entry)
            removed_values.append({**entry, "value": removed["_value"]})
        if modality in _PIXEL_RISK or "SECONDARY" in image_type:
            report["check_pixels"].append(str(target.relative_to(out)))
        if defacer and modality in _FACE_MODALITIES:
            face_series[str(target.parent.relative_to(out))] = modality
    if defacer:
        report["dicom_not_defaced"] = [{"series": series, "modality": modality}
                                       for series, modality in sorted(face_series.items())]
    for path in files:
        if path in headers:
            continue
        relative = path.relative_to(src)
        if str(path).lower().endswith(_NIFTI_SUFFIXES):
            if defacer and defacer.applies_to(relative.as_posix()):
                failure = defacer.apply(path, out / relative)
                if failure:
                    report["refused_deface_failed"].append({"file": str(relative), **failure})
                    continue
                report["defaced"].append(str(relative))
            else:
                _clean_nifti(path, out / relative)
                if defacer:
                    report["deface_not_matched"].append(str(relative))
            report["nifti_paths_kept"].append(str(relative))
            report["written"] += 1
        elif str(path).lower().endswith(_UNSCRUBBED_VOLUME_SUFFIXES):
            report["refused_volume_format"].append({"file": str(relative),
                                                    "reason": _UNSCRUBBED_REASON})
        else:
            report["skipped"].append(str(relative))
    if key:
        Path(key).parent.mkdir(parents=True, exist_ok=True)
        with _private_file(key, newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["pseudonym", "original_patient_id"])
            for original, pseudonym in sorted(tool.pseudonyms.items(), key=lambda kv: kv[1]):
                writer.writerow([pseudonym, original])
    if removed_text:
        Path(removed_text).parent.mkdir(parents=True, exist_ok=True)
        with _private_file(removed_text) as handle:
            handle.write(json.dumps(removed_values, indent=1))
    report["patients"] = len(tool.pseudonyms)
    return report


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="potato deid",
        description="Make a de-identified copy of a directory of DICOM and NIfTI files: "
                    "identifying and private DICOM attributes removed, UIDs replaced, NIfTI "
                    "text fields emptied. Not a validated PS3.15 implementation. Pixels are "
                    "read only with --ocr, and faces removed only with --deface: see the "
                    "report.")
    parser.add_argument("source", help="directory to read")
    parser.add_argument("output", help="directory to write (must not be inside the source)")
    parser.add_argument("--key", help="write the pseudonym table here (outside the output); "
                                      "it re-identifies the data, so keep it secure")
    parser.add_argument("--salt", help="secret for the new UIDs; the same salt gives the same "
                                       "UIDs on a later run (random when not given)")
    parser.add_argument("--keep-dates", action="store_true",
                        help="keep dates and times (retain longitudinal temporal information)")
    parser.add_argument("--report", help="write the report as JSON here (readable by its "
                        "owner only); '-' prints it instead. Without it only a summary is "
                        "printed: the report quotes the free text that was kept")
    parser.add_argument("--ocr", action="store_true",
                        help="OCR every DICOM image's pixels with Presidio and do not write "
                             "one that shows identifying text (needs the deid-ocr extra and "
                             "Tesseract)")
    parser.add_argument("--scan-text", action="store_true",
                        help="read every free-text DICOM value with Presidio's analyzer and "
                             "empty the ones with identifying text (listed under text_removed; "
                             "needs the deid-text extra)")
    parser.add_argument("--text-min-score", type=float, default=0.5, metavar="SCORE",
                        help="with --scan-text, the lowest finding score that removes a value "
                             "(default 0.5)")
    parser.add_argument("--text-allow", metavar="FILE",
                        help="with --scan-text, a file of values (one per line) never to remove, "
                             "such as eponyms the analyzer takes for names (\"Wilms tumor\")")
    parser.add_argument("--removed-text", metavar="FILE",
                        help="with --scan-text, write the removed values themselves here as "
                             "JSON (outside the input and output), to review and put back; it "
                             "holds identifying text, so keep it with the key")
    parser.add_argument("--privacy-filter", action="store_true",
                        help="add the OpenAI Privacy Filter, a local model, to the recognizers "
                             "--ocr and --scan-text use (needs the deid-pf extra; about 2.8 GB "
                             "downloaded on first use)")
    parser.add_argument("--deface", metavar="COMMAND",
                        help="run this command on each NIfTI/MGZ file, e.g. "
                             "\"pydeface {in} --outfile {out}\"; {in} and {out} are whole "
                             "arguments, it runs without a shell on a scrubbed copy, and a file "
                             "it fails on is not written")
    parser.add_argument("--deface-match", metavar="REGEX",
                        help="deface only the NIfTI/MGZ files whose relative path matches "
                             "(default: all)")
    parser.add_argument("--deface-timeout", type=float, default=900.0, metavar="SECONDS",
                        help="give up on a file after this long (default 900)")
    args = parser.parse_args(argv)
    allow = None
    if args.text_allow:
        try:
            allow = Path(args.text_allow).read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            print(f"potato deid: cannot read --text-allow: {exc}", file=sys.stderr)
            return 2
    try:
        report = deidentify_tree(args.source, args.output, salt=args.salt,
                                 keep_dates=args.keep_dates, key=args.key, ocr=args.ocr,
                                 deface=args.deface, deface_match=args.deface_match,
                                 deface_timeout=args.deface_timeout, scan_text=args.scan_text,
                                 text_min_score=args.text_min_score,
                                 privacy_filter=args.privacy_filter, text_allow=allow,
                                 removed_text=args.removed_text)
    except (DeidError, ImportError) as exc:
        print(f"potato deid: {exc}", file=sys.stderr)
        return 2
    text = json.dumps(report, indent=2)
    if args.report and args.report != "-":
        # check_text quotes the free text that was kept, which a person still
        # has to read for names: the report is kept like the key, not shared.
        with _private_file(args.report) as handle:
            handle.write(text)
    print(f"Wrote {report['written']} file(s) for {report['patients']} patient(s).")
    if report["refused_burned_in"]:
        print(f"Not written, BurnedInAnnotation YES: {len(report['refused_burned_in'])}")
    if report.get("refused_text_in_pixels"):
        print(f"Not written, OCR found identifying text in the pixels: "
              f"{len(report['refused_text_in_pixels'])} (refused_text_in_pixels)")
    if report.get("refused_ocr_failed"):
        print(f"Not written, pixels could not be read: {len(report['refused_ocr_failed'])} "
              f"(refused_ocr_failed)")
    if report["check_pixels"]:
        print(f"Look at the pixels of {len(report['check_pixels'])} image(s) for burned-in text "
              f"(listed in the report)"
              + (". OCR found none in them, which does not prove there is none."
                 if report["ocr"]["ran"] else "."))
    if report.get("defaced"):
        print(f"Defaced {len(report['defaced'])} NIfTI/MGZ file(s).")
    if report.get("refused_deface_failed"):
        print(f"Not written, defacing failed: {len(report['refused_deface_failed'])} "
              f"(refused_deface_failed)")
    if report.get("dicom_not_defaced"):
        print(f"{len(report['dicom_not_defaced'])} DICOM MR/CT series written but NOT defaced: "
              f"convert them to NIfTI (dcm2niix), deface, and run again "
              f"(dicom_not_defaced).")
    if report.get("text_removed"):
        print(f"Emptied {len(report['text_removed'])} free-text value(s) with identifying text "
              f"(text_removed in the report).")
    if report["check_text"]:
        print(f"Read {len(report['check_text'])} free-text value(s) for names before release "
              f"(check_text in the report).")
    if report["refused_volume_format"]:
        print(f"Not written, NRRD/MetaImage/Analyze/MINC headers are not scrubbed: "
              f"{len(report['refused_volume_format'])} (refused_volume_format; convert them "
              f"to NIfTI first)")
    if report["skipped"]:
        print(f"Not copied (not DICOM or NIfTI): {len(report['skipped'])}")
    if args.report == "-":
        print(text)
    elif not args.report:
        # The report used to be printed here whenever --report was left out,
        # names the scan missed and all, into whatever captures stdout (a
        # job log, a CI log). Only on request now.
        print("The full report (with the kept free text to read for names) was not "
              "written: pass --report <file>, or --report - to print it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
