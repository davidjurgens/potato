# Medical Imaging Data

Potato can show DICOM series, NIfTI, MGZ, NRRD, MetaImage, Analyze and MINC
volumes, and 2D DICOM images to annotators. This page covers what to do with such data before and while it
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
- Raw DICOM, NIfTI, MGZ, NRRD, MetaImage, Analyze and MINC files, and raw
  EEG and ECG recordings (EDF/BDF, WFDB, BrainVision, EEGLAB, HL7 aECG), are
  not served as they are unless an administrator sets
  `serve_raw_medical_files`; the volume routes send rendered slices and voxel
  values, and the signal routes send samples.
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
- **NRRD, MetaImage, Analyze and MINC** files are not written: their headers
  can hold free text (NRRD key/value pairs, MINC attributes, an Analyze
  description) that `potato deid` does not scrub. Each is listed under
  `refused_volume_format` with that reason. Convert them to NIfTI (with
  `SimpleITK`, `nibabel` or 3D Slicer) and run `potato deid` on the NIfTI
  files.
- Other files (JSON sidecars, spreadsheets, notes, and the `.raw` data files
  beside a NRRD or MetaImage header) are not copied, and are listed under
  `skipped`.

What it does not do:

- It is not a validated implementation of the DICOM PS3.15 Basic
  Application Level Confidentiality Profile, whose Annex E lists several hundred
  attributes. For regulated work use a validated tool, such as the RSNA
  Clinical Trial Processor.
- It removes free text only with `--scan-text` (below). Without it,
  labels, descriptions and comments that are not on its list (an RTSTRUCT's
  ROI names and structure set label, say) are kept, because some of them are
  what annotators need, and every value is listed under `check_text` in the
  report, with its file, for a person to read before the data is released.
- It reads pixels only with `--ocr` (below). Without it, an image marked
  BurnedInAnnotation YES is not written, and ultrasound, secondary captures
  and scanned documents are written but listed under `check_pixels` for a
  person to look at.
- It removes faces only with `--deface` (below).

### Text in the pixels: `--ocr`

```bash
pip install 'potato-annotation[deid-ocr]'
brew install tesseract            # or: apt-get install tesseract-ocr
potato deid raw_scans/ project/media/ --ocr --report deid_report.json
```

`--ocr` runs every DICOM image through
[Presidio](https://microsoft.github.io/presidio/image-redactor/)'s image
analyzer (MIT licence): Tesseract reads the text, and Presidio's recognizers
look for names, dates, ID numbers and other identifiers in it. An image in
which it finds any is not written. The report lists it under
`refused_text_in_pixels` with the entity type, score and box of each finding,
in the image's own pixel coordinates, for the first frame that had any. The
text itself is left out, because it is the identifying information. The
report is still not for release: `check_text` quotes the free-text values
that were kept, which can hold a name the scan missed. It is written readable
by its owner only, like the key; keep it with the key, not with the data.

Each frame is converted to 8 bits the way a viewer shows it: rescale slope
and intercept, then the file's first window, inverted for MONOCHROME1. The
full range of values is read as a second image, in case the text sits
outside the window. Colour images are read as RGB, and every frame of a
multi-frame image is read until one has a finding. An image whose longer
side is under 1000 pixels is enlarged up to three times first, because
Tesseract misreads small overlay text. An image whose pixels cannot be decoded, or on which the
analyzer raises an error, is not written either, and is listed under
`refused_ocr_failed`.

OCR misses text: stylized fonts, low contrast, text over anatomy. So the
`check_pixels` list is kept even when OCR found nothing, and those images
still need a person to look at them. Presidio's analyzer also loads a spaCy
model (`en_core_web_lg`), which it downloads on first use if it is missing;
on an offline machine, install the model beforehand. Without the package or
the Tesseract binary, `--ocr` stops before writing anything and says what to
install.

### Names in free text: `--scan-text`

```bash
pip install 'potato-annotation[deid-text]'
potato deid raw_scans/ project/media/ --scan-text --report deid_report.json
```

`--scan-text` runs Presidio's text analyzer on every free-text value that
`check_text` would list, and on coded text that the list leaves out
(CodeMeaning and CodeValue, where a local code can say "contoured by" and a
name). A value with a finding scoring 0.5 or more
(`--text-min-score`) is emptied in the written file, and listed under
`text_removed` with its file, its attribute and the entity types and scores
of the findings. The value itself is left out of the report. In a
multi-valued attribute, only the flagged values are removed. With `--keep-dates`,
date findings do not remove a value. A value on which the analyzer raises an
error is removed too, with the entity type `SCAN_FAILED`.

Values with no finding are written and still listed under `check_text`. The
analyzer can miss names, such as initials or a nickname in an ROI name, so
the list still needs a person to read it.
Presidio's spaCy model is needed here too (see `--ocr` above).

It also removes labels annotators need. In a test on structure and series
names, Presidio took eponyms for people ("Wilms tumor", "Morton neuroma",
"Baker cyst"), "Right Parotid" for a place and "Week 6 PET" for a date, each
at a score of 0.85; the Privacy Filter took "SIEMENS Avanto" for a person.
Two options help:

- `--removed-text FILE` writes the removed values themselves, with their
  files and findings, as JSON. It holds identifying text, so it must be
  outside the input and output directories, and may not be the key file;
  keep it with the key. Both files are written readable only by their owner
  (mode 0600).
- `--text-allow FILE` lists values never to remove, one per line, compared
  after leading and trailing spaces are dropped.

Run once with `--removed-text`, read what was removed, put the false
positives in the `--text-allow` file, and run again.

Presidio alone also misses identifiers. At the default score it removed
none of "call 734-555-0199", "MRN 12345678" and "SSN 123-45-6789"; with
`--privacy-filter` all three were removed. Neither removed the street
address "1500 E Medical Center Dr".

### The OpenAI Privacy Filter: `--privacy-filter`

```bash
pip install 'potato-annotation[deid-pf]'
potato deid raw_scans/ project/media/ --scan-text --ocr --privacy-filter \
    --report deid_report.json
```

`--privacy-filter` adds the
[OpenAI Privacy Filter](https://huggingface.co/openai/privacy-filter)
(Apache-2.0) to the recognizers that `--scan-text` and `--ocr` use,
alongside Presidio's own. It is a token-classification model that runs on
this machine (on a GPU or Apple silicon when there is one) and labels
people, addresses, dates, email addresses, phone numbers, URLs, account
numbers and secrets. The report names its findings `PRIVATE_PERSON`,
`PRIVATE_ADDRESS`, `PRIVATE_DATE`, `PRIVATE_EMAIL`, `PRIVATE_PHONE`,
`PRIVATE_URL`, `ACCOUNT_NUMBER` and `SECRET`.

It needs transformers 5.6 or later and torch. The model weights, about
2.8 GB, download from Hugging Face the first time; on an offline machine,
download `openai/privacy-filter` beforehand. If the packages are missing or
the model cannot be loaded, `potato deid` stops before writing anything and
says why. `--privacy-filter` needs `--scan-text` or `--ocr`.

### Faces: `--deface`

Structural MR and CT of the head show the face. `--deface` runs your
defacing tool on each NIfTI and MGZ file:

```bash
potato deid raw_scans/ project/media/ --deface "pydeface {in} --outfile {out}" \
    --deface-match 'anat/.*T1w\.nii\.gz$' --report deid_report.json
```

- The command is split like a shell line and run without a shell. `{in}`
  and `{out}` must each be a whole argument.
- `{in}` is a header-scrubbed copy in a temporary directory, never the
  source file. The file the tool writes to `{out}` is scrubbed again, since
  a defacer can add its own header text, before it goes in the output tree.
- `--deface-match REGEX` limits it to the relative paths the expression
  matches. The default is every NIfTI and MGZ file. Files it does not match
  are written without defacing and listed under `deface_not_matched`.
- `--deface-timeout` (default 900 seconds) gives up on a file and stops the
  tool; on Linux and macOS, anything the tool started is stopped too.
- A file whose command exits with an error, times out, or writes no
  readable image is not written. It is listed under `refused_deface_failed`
  with the exit code and the last 400 characters of the tool's stderr.
- Files defaced are listed under `defaced`.

DICOM series cannot be defaced this way. With `--deface`, DICOM MR and CT
series are still written, but are listed under `dicom_not_defaced`, each
with its output folder (`series`) and `modality`; convert them to NIfTI
(`dcm2niix`), deface those, and use the NIfTI files instead.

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

## Sending images to a model server

With `prefill_model` or `monai_label.loop` (see [MONAI
Label](../annotation-types/multimedia/volume_annotation.md#starting-from-a-model-monai-label)),
Potato sends volumes, and with the loop also labels, to a MONAI Label
server: the voxels and the affine, with no file or DICOM header text. The
loop sends each item's id as the image id. Do not build item ids from
accession numbers, patient IDs or names when items go to a model server.
MONAI Label has no authentication of its own beyond an optional token, so
run it on the same machine or network as Potato.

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
