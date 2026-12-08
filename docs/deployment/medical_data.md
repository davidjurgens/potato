# Medical Imaging Data

Potato can show DICOM series, NIfTI and MGZ volumes, and 2D DICOM images to
annotators. This page covers what to do with such data before and while it
is on a Potato server.

Potato is an annotation tool, not a medical device. Do not use it, or the
labels it shows, for diagnosis or treatment.

## De-identified data only

Potato expects de-identified data. It has no business associate agreement
with anyone, keeps annotations and media in ordinary files under the task
directory, and is not built to the requirements that HIPAA, the GDPR's
special-category rules or an ethics board may place on identifiable health
data. Whether a dataset counts as de-identified is for your institution's
rules to decide.

Within those limits, Potato keeps identifying data from annotators where it
can:

- Only the DICOM tags a scheme lists in `display_tags` reach the page, and
  identifying ones only when also listed in `allow_identifying_tags`.
- Raw DICOM, NIfTI and MGZ files are not served as they are unless an
  administrator sets `serve_raw_medical_files`; the volume routes send
  rendered slices and voxel values.
- A file an item names is served only to people who have that item (the
  default `media_access: per_item`).
- Images marked BurnedInAnnotation YES are refused. That check trusts the
  tag; see [Clinical and Pathology Formats](../annotation-types/science/clinical_formats.md).

## De-identifying before import: `potato deid`

```bash
potato deid raw_scans/ project/media/ --key ../keys/deid_key.csv --report deid_report.json
```

It writes a de-identified copy of a directory tree:

- **DICOM**: identifying attributes (patient, visit, procedure, institution,
  personnel, and OriginalAttributesSequence) and every private attribute
  are removed at any depth. Beyond that list, every person name is removed
  and every date and time emptied wherever they appear (an RTSTRUCT's
  ReviewDate, a reviewer in a nested sequence), and TimezoneOffsetFromUTC
  is removed. The patient name and ID become a pseudonym
  (`sub-001`, `sub-002`, ... in sorted order of the original patient IDs)
  and the study date, accession number and similar are emptied. Every
  instance UID, and every reference to one, is replaced by a UID derived
  from the original and `--salt`, so an RTSTRUCT or SEG still points at its
  images. Files are written as `<pseudonym>/<series>/<nnnn>.dcm`, because
  original file and folder names often hold a name or a date.
  `--keep-dates` keeps dates and times.
- **NIfTI** is copied with its free-text header fields emptied, and **MGZ**
  with only its voxels and affine. Their relative paths are kept and listed
  in the report, since a file name can hold a name too.
- Other files (JSON sidecars, spreadsheets, notes) are not copied, and are
  listed.

What it does not do:

- It is not a validated implementation of the DICOM PS3.15 Basic
  Application Confidentiality Profile, whose Annex E lists several hundred
  attributes. For regulated work use a validated tool, such as the RSNA
  Clinical Trial Processor.
- It does not remove free text. Labels, descriptions and comments that are
  not on its list (an RTSTRUCT's ROI names and structure set label, say) are
  kept, because some of them are what annotators need, and every value is
  listed under `check_text` in the report, with its file, for a person to
  read before the data is released.
- It does not read pixels. An image marked BurnedInAnnotation YES is not
  written, and ultrasound, secondary captures and scanned documents are
  written but listed under `check_pixels` for a person to look at.
- It does not remove faces. Deface structural MR first (pydeface,
  `mri_deface`).

The key file (`--key`) maps each pseudonym to its original patient ID. It is
what re-identifies the data, so the command refuses to write it inside the
output directory; keep it where annotators and the server cannot reach it.
The same `--salt` gives the same UIDs on a later run, so a series
de-identified twice keeps its references.

## Images from a PACS

A study can read series from a DICOMweb server instead of copying files into
the media directory (see [Series on a DICOMweb
server](../annotation-types/multimedia/volume_annotation.md#series-on-a-dicomweb-server)).
The series are fetched on first use and kept, headers included, under
`<task_dir>/.potato/dicomweb/`, which no backup or archive copies, so the same
rules apply as for files on disk: only de-identified data, and that folder
protected like the media one.
Potato fetches only series that an item names, from servers the config names.

## Where to run it

Run a task with medical images on a machine your institution controls: your
own server ([VPS](deploy-vps.md), [local](deploy-local.md)) or an
[air-gapped one](air_gap.md). Hosted targets such as Hugging Face Spaces and
temporary share URLs put the data on a third party's machines; use them only
for data cleared for that, such as public datasets.

Potato records annotations and the time spent on each item, not every image
request. For a record of who fetched which file, keep your
[reverse proxy's](reverse-proxy.md) access log.

## Related

- [3D Medical Volumes](../annotation-types/multimedia/volume_annotation.md)
- [Clinical and Pathology Formats](../annotation-types/science/clinical_formats.md)
- [Media Ingest](../annotation-types/multimedia/media_ingest.md) (2D DICOM)
