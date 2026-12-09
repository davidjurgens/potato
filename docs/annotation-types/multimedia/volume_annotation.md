# 3D Medical Volumes (DICOM & NIfTI)

Segmenting CT and MR volumes: a DICOM series or a NIfTI file is shown in three
linked views (axial, coronal, sagittal), and annotators paint label masks
(with the brush, or by closing a polygon), draw boxes on slices, and fill the
slices between painted ones by interpolation. Masks export as a NIfTI label
volume, a BIDS `_dseg` derivative, a DICOM SEG or an RTSTRUCT. An RTSTRUCT, a
DICOM SEG, or an integer label map from an automated segmentation
(FreeSurfer, TotalSegmentator, nnU-Net) can provide the starting masks, so
annotators correct a model's output instead of painting from nothing.

Potato is an annotation tool, not a medical device: do not use it, or the
labels it shows, for diagnosis or treatment.

```yaml
annotation_schemes:
  - annotation_type: volume_annotation
    name: ct_segmentation
    description: Outline the lesion and the bone ring
    source_field: volume          # item field naming the volume
    labels:
      - {name: Lesion, color: "#e6553a", key_value: "1"}
      - {name: Bone, color: "#3a8ee6", key_value: "2"}
    default_window: Soft tissue
    display_tags: [Modality, BodyPartExamined, SliceThickness]
```

```json
{"id": "case_001", "volume": "case_001_ct"}
{"id": "case_002", "volume": "case_002.nii.gz"}
```

`volume` is relative to `media_directory`: a directory holding one DICOM
series, or a volume file: NIfTI (`.nii`, `.nii.gz`), FreeSurfer (`.mgz`,
`.mgh`), NRRD (`.nrrd`, `.nhdr`), MetaImage (`.mha`, `.mhd`), Analyze 7.5
(`.hdr` with its `.img`) or MINC (`.mnc`). See [Inputs](#inputs) for what
each reader takes. It needs the `volumes` extra:

```bash
pip install 'potato-annotation[volumes]'
# pydicom, nibabel, highdicom, python-gdcm (compressed DICOM), h5py (MINC 2)
```

Runnable example, with a generated CT phantom as both a DICOM series and
NIfTI, an RTSTRUCT, and an MGZ label map with a BIDS `dseg.tsv`:
[`examples/image/ct-volume/`](https://github.com/davidjurgens/potato/tree/master/examples/image/ct-volume)
(run `generate_volume.py` in it first).

---

## Configuration

| Key | Default | Description |
|---|---|---|
| `name` | required | Scheme name |
| `description` | required | The question shown above the viewer |
| `labels` | required unless `label_lut` gives them | Names, or `{name, color, key_value, value, swc_type}`. `value` is the integer the label has in label maps, 1 to 65535 (see [Label values and label tables](#label-values-and-label-tables)). `swc_type` is the SWC structure type of a label's skeleton nodes (see [Tracing skeletons](#tracing-skeletons)). At most 1000 labels |
| `label_lut` | none | A FreeSurfer colour LUT or a BIDS `dseg.tsv`, relative to `task_dir`, that supplies label names, colours and values |
| `label_lut_values` | all rows | The table's values to make labels of, such as `[17, 53]` for the two hippocampi |
| `source_field` | `volume` | Item field holding the volume path |
| `tools` | `navigate`, `brush`, `eraser`, `box`, `polygon` | Any of those and `skeleton`, `point`, `ruler`, `threshold` and `grow_cut` (`navigate` is always added; the last five only when listed) |
| `views` | `axial`, `coronal`, `sagittal` | Any of those and `oblique`, a plane at any angle (see [The oblique view](#the-oblique-view)) |
| `exclusive_labels` | `false` | `true`: a voxel holds at most one label (see [One label per voxel](#one-label-per-voxel)) |
| `link_zoom` | `true` | Zooming one view zooms the others about their crosshairs. The viewer has a **Link zoom** box to turn it off and on |
| `grow_cut_margin` | `16` | How far, in voxels, **Grow** looks past the selected label's strokes (1 to 128) |
| `frame_field` | none | Item field holding the frame a 4D volume opens at, counting from 0 (see [4D volumes](#4d-volumes)) |
| `overlays` | none | Surfaces and tractograms to draw over the views, `[{name, field, color}]` (see [Surfaces and tracts](#surfaces-and-tracts)) |
| `compare` | none | `{field, name, transform_field}`: another volume of the item, such as an earlier scan, shown below the views (see [Comparing with an earlier scan](#comparing-with-an-earlier-scan)) |
| `default_window` | first preset | Name of the window preset to start in: one of `window_presets`, a built-in CT preset (Soft tissue, Lung, Bone, Brain), `Auto`, or a percentile preset (`Narrow (5-95%)`, `Wide (0.5-99.5%)`) |
| `window_presets` | none | Extra presets, `{name, center, width}`, listed first. A NIfTI file has no modality header, so fixed CT presets for NIfTI data come from here |
| `brush_size` | `2` | Starting brush radius, in voxels of the finest axis; a positive number |
| `prefill_rtstruct_field` | none | Item field naming an RTSTRUCT, or a DICOM SEG, whose ROIs or segments become the starting masks |
| `prefill_model` | none | `{server, model}`: start items that name no RTSTRUCT or label map from a MONAI Label model (see [Starting from a model](#starting-from-a-model-monai-label)) |
| `prefill_labelmap_field` | none | Item field naming an integer label map (NIfTI or MGZ) on the image's grid whose values become the starting masks. With both prefill fields set, an item that fills the RTSTRUCT field starts from it |
| `bids_subject_field`, `bids_session_field` | item id, none | Item fields giving the BIDS subject and session for the `bids_dseg` export |
| `engine` | `canvas` | `niivue` adds a 3D panel under the slice views (see [The 3D view](#the-3d-view)) |
| `nsd_tolerance_mm` | `2` | Tolerance in mm for the normalised surface Dice in the agreement report |
| `sequences` | none | Other volumes of the item to show, `[{name, field}]` (each `field` an item field naming a volume on the same grid). The `source_field` volume is listed first, as `Primary` unless an entry names it |
| `bids_desc` | `rater` | What `desc` holds in `bids_dseg` file names: `rater` (`rater1`, `rater2`, ...) or `user_id` |
| `display_tags` | none | DICOM header keywords shown under the views |
| `allow_identifying_tags` | none | Identifying keywords from `display_tags` that may be shown (see below) |

### Label values and label tables

Each label has an integer `value`: the number it has in a label map, on the
way in (`prefill_labelmap_field`) and on the way out (`volume_nifti`,
`bids_dseg`). A label without one takes the smallest number no other label
uses, so with no values given the first label is 1, the second 2, as before.

`label_lut` reads the names, colours and values from a table instead:

```yaml
    label_lut: luts/FreeSurferColorLUT.txt
    label_lut_values: [17, 53]        # Left- and Right-Hippocampus
    prefill_labelmap_field: aseg      # an item field naming aseg.mgz
```

A FreeSurfer LUT is whitespace separated `value name R G B A` with `#`
comments; a BIDS `dseg.tsv` has the columns `index` and `name`, and
optionally `color` as `#rrggbb`. Value 0 is background. Labels listed under
`labels` come first and keep their own settings, taking the table's value
when their name is in it; the table's other rows follow, limited to
`label_lut_values` when that is set. A table with a repeated value or name
is refused when the config loads.

### Patient information in DICOM headers

DICOM headers usually carry the patient's name, ID, birth date and
institution. Annotators see only the keywords listed in `display_tags`, and a
keyword the DICOM de-identification basic profile (PS3.15) removes, such as
`PatientName`, `PatientID`, `PatientBirthDate`, `InstitutionName`,
`AccessionNumber`, dates, UIDs, and the study and series descriptions, is
shown only if it is also listed in `allow_identifying_tags`. The server
enforces this per schema, so a request cannot ask for other tags.

The raw files are not served: `/media/` refuses DICOM files (recognised by
content, with or without a `.dcm` suffix), NIfTI, MGZ, NRRD, MetaImage,
Analyze and MINC files, and the clinical recordings listed in [Clinical and
Pathology Formats](../science/clinical_formats.md), signed in or not, so a
header cannot be downloaded around the filter. Set
`serve_raw_medical_files: true` at the top level of the config to allow
downloads. The raw files are then served like every other file under
`/media/`: to a signed-in user who has an item that names the file (see
`media_access`), headers and all, so turn it on only for de-identified data.
The slice images and the volume description need a signed-in user too.

Three things the filter cannot cover:

- **File and directory names** reach the browser, in the item data and in
  error messages. PACS exports often name directories after the patient's
  name or record number, so use pseudonymous names (`case_001/`).
- **Pixels.** A series marked `BurnedInAnnotation` YES (common for
  ultrasound and secondary captures) may have patient details written into
  the image, and is refused when loaded. Pixels in a series without that
  flag are not inspected.
- **The files on disk** stay as uploaded. De-identify them before upload
  when the people running the server must not have identifying data either.

A DICOM SEG or RTSTRUCT export copies the patient and study modules from
the source images, as DICOM requires; a NIfTI export carries none.

## Using it

- **Slices.** Scroll over a view, use the slider under it, or <kbd>&uarr;</kbd>
  / <kbd>&darr;</kbd> (and Page Up / Page Down) on the focused view. The
  yellow crosshair shows where the other two views cut this one.
- **Navigate** (<kbd>n</kbd>): click a point to move the other views to it;
  drag to pan a zoomed view.
- **Zoom and pan.** <kbd>Ctrl</kbd>+scroll zooms about the pointer, and
  <kbd>+</kbd> / <kbd>-</kbd> about the crosshair on the focused view, up to
  16 times. A middle-button drag pans in any tool. <kbd>0</kbd> or **Fit**
  shows every whole slice again. The zoom keys give way to a label that uses
  the same key as its `key_value`.
- **Readout.** Under the views, the voxel under the pointer, its position in
  millimetres (R/L, A/P, S/I, from the file's affine) and its value in the
  file, before the window.
- **Brush** (<kbd>b</kbd>) and **Eraser** (<kbd>e</kbd>) paint and erase the
  selected label. A stroke on the coronal or sagittal view writes into every
  axial slice it crosses.
- **Polygon** (<kbd>p</kbd>): click points, then double-click or
  <kbd>Enter</kbd> to close (<kbd>Esc</kbd> cancels). The closed polygon paints
  its region into the selected label's mask on that slice, as the brush would,
  so it is part of the exported mask and of Dice; undo takes it back.
- **Point** (<kbd>t</kbd>) and **Ruler** (<kbd>r</kbd>), when listed in
  `tools`: a point marks one voxel; a ruler is a drag whose length is shown in
  millimetres while drawing and kept as `length_mm`. Both are listed under the
  views like boxes and export to `__shapes.json` in voxel coordinates.
- **Box** (<kbd>x</kbd>): drag a box. Boxes are not mask voxels: they are
  listed under the views, where a click jumps to the slice and **Remove**
  deletes one, and they export to `__shapes.json`.
- **Skeleton** (<kbd>k</kbd>): trace a branching structure. See
  [Tracing skeletons](#tracing-skeletons).
- **Threshold** (<kbd>o</kbd>), when listed in `tools`: drag a box around a
  structure on an axial, coronal or sagittal slice. Otsu's method splits the
  values in the box into two groups and keeps the group the box's centre is
  in, then splits that group again while it still holds two clearly
  different groups of values. A box around a lesion that also takes in air
  or bone ends with the lesion's values. Of those voxels, the connected
  region holding the centre is added to the selected label on that slice,
  and the status line gives the value range used. Draw the box with the
  structure at its centre.
- **Grow** (<kbd>g</kbd>), when `grow_cut` is listed in `tools`: grows the
  selected label from its strokes into the voxels around them, in 3D, by
  grow-cut. A few strokes inside a structure, or one Threshold slice, are
  enough. Other labels' voxels stop it, and so does a box `grow_cut_margin`
  voxels larger than the strokes on every side, so paint where the structure
  ends if it runs on into tissue of the same brightness. The status line
  says how many voxels were added; Undo removes them. A run stops after 200
  passes and says so; press Grow again to continue it. Each annotator can
  run one Grow at a time, and the server runs two at once.
- **Link zoom**: on by default; see `link_zoom`.
- **Labels**: click one, or press its `key_value`. The ◉ button beside a
  label hides or shows it; painting a hidden label shows it again.
- **Opacity** and **Outlines only** change how the masks are drawn, not what
  is stored.
- **Brush only on intensities from … to …**: tick it and give either bound or
  both, and the brush paints only voxels whose value in the file is in that
  range: a stroke over a bone edge in CT takes the bone and leaves the soft
  tissue. The eraser is not limited.
- **Window**: pick a preset, or right-drag on an image (left and right
  change the width, up and down the centre).
- **Interpolate** (<kbd>i</kbd>): fills the slices between painted slices of
  the selected label, along the view it was last painted on: outline every
  fifth coronal slice and the coronal slices between are filled. Paint the first and last slice and one or
  more in between where the shape changes; the filled slices are ordinary
  mask and can be painted over. **Undo** (<kbd>Ctrl</kbd>+<kbd>Z</kbd>)
  removes them. Two outlines that do not overlap blend to nothing in the
  middle; those slices stay empty and the status line names them. A blended
  slice smaller than a tenth of the smaller painted outline counts as empty
  too, instead of leaving a few stray pixels.

- **Sequence**, when the scheme lists `sequences`: shows another volume of
  the item, such as FLAIR beside T1. The masks are voxels, so they stay where
  they are; a sequence on another grid (a different shape, or an affine more
  than 0.001 mm away) is disabled with the reason.

Views are drawn in radiological convention: the patient's right is on the
viewer's left. Every volume is put in one orientation (RAS) when read, so
the views are anatomical whatever order the scanner wrote the slices in. For
an oblique acquisition the three views are the planes of the nearest
orthogonal grid, not true axial, coronal and sagittal planes.

## The oblique view

With `oblique` in `views`, a fourth view shows a plane through the
crosshair at any angle: the two **Tilt** sliders under it turn the plane
front to back and left to right, up to 90 degrees each way. Its slider, the
arrow keys and the scroll wheel move the plane along its own direction, and
the label above the view gives the tilts and that offset in millimetres. At
zero tilt it is the axial view, and a 90 degree front-back tilt gives the
coronal view.

The brush and the eraser paint on it: each cell of the plane paints the
voxel nearest to it, so a stroke on the oblique view is saved in the same
masks as any other stroke and shows in the other views. The other tools work
on the axial, coronal and sagittal views. In Navigate mode a click moves the
crosshair to the voxel clicked, and the plane then passes through it.

The server draws the plane, interpolating the volume's values between
voxels. Its cells are as large as the volume's smallest voxel side, and a
plane is at most 768 cells across.

## One label per voxel

By default labels may overlap: a voxel can be in Lesion and in Organ. With
`exclusive_labels: true` a voxel holds at most one label. A stroke (brush,
polygon, painting in the 3D panel) takes the voxels it covers from any
other label. Tools that compute a region (Threshold, Grow, Interpolate) fill
only voxels no other label holds, so they do not undo someone's painting.
Starting masks from an RTSTRUCT are loaded as they are, overlaps included.

## 4D volumes

A 4D NIfTI or MGZ (fMRI, dynamic contrast, cardiac cine) opens at its first
frame, or at the frame the item's `frame_field` names, and a **Frame**
slider steps through the others. The masks are on the volume's grid and
apply to every frame. A point, ruler or box records the frame it was drawn
on (`frame`). For a mask per frame, such as end-diastole and
end-systole, make one item per frame and set `frame_field`. The 3D panel
shows the same frame as the slice views. A 4D label map is refused as a
starting point; save the frame wanted as its own file. 4D DICOM series are
not read.

## Surfaces and tracts

`overlays` draws files an item names over the views, for looking only:

```yaml
overlays:
  - {name: Pial, field: pial_surface, color: "#facc15"}
  - {name: Corticospinal tract, field: tracts}
```

- **Surfaces**: GIfTI (`.surf.gii`) and FreeSurfer surfaces (`lh.pial`,
  `rh.white`, ...). Each slice view draws the line where the surface crosses
  its plane.
- **Tracts**: TrackVis `.trk` and MRtrix `.tck`. Each slice view draws the
  points within half a slice of its plane. A tractogram over 1.5 million
  points is thinned by keeping every n-th streamline. Files over 256 MB
  are refused, since a tractogram is read whole before it is thinned.

The 3D panel shows both in 3D. A checkbox for each overlay, beside
**Outlines only**, hides or shows it. The server reads the file and sends only its coordinates, on
the volume's grid: no header text reaches the browser (a FreeSurfer surface
records who made it and when).

Coordinates are taken as scanner millimetres, which is what tract files
hold and what GIfTI surfaces from fMRIPrep and Connectome Workbench hold. FreeSurfer's own surface files hold coordinates relative to
the volume's centre instead; the `cras` line FreeSurfer 6 and later write
moves them, and a surface without one is refused (convert it with
`mris_convert --to-scanner`).

## Comparing with an earlier scan

`compare` shows another volume of the item read-only below the views, such
as the baseline scan beside a follow-up:

```yaml
compare: {name: Baseline, field: baseline_scan, transform_field: registration}
```

Its three views follow the crosshair: the crosshair's voxel goes to scanner
millimetres, through the item's registration when `transform_field` gives
one, and into the other volume's voxels. A click on it moves the crosshair
back the same way, and scrolling it steps its slice. Nothing is resampled,
so each scan is shown on its own grid. Without a registration the two scans
are matched by scanner coordinates, which only lines them up when the
patient lay in the same place.

The registration maps a point of the labelled volume to the same point of
the comparison, in millimetres. That is the direction ITK and ANTs write
for a registration whose fixed image is the labelled volume and whose
moving image is the comparison. It can be:

- a 4 x 4 matrix in the item, in RAS millimetres;
- a text file of four rows of four numbers, in RAS millimetres;
- an ITK text transform (`#Insight Transform File`) holding one affine; it
  is in LPS millimetres and is converted. Save a rigid transform as an
  `AffineTransform` first (`ConvertTransformFile` or `antsApplyTransforms`
  can).

## The 3D view

`engine: niivue` adds a panel under the slice views that shows the volume and
the masks in 3D (volume rendering, or three planes you can turn), drawn by
[NiiVue](https://niivue.com) (BSD-2, vendored with Potato and loaded only on
pages that use it). Drag to rotate. The masks update a moment after each
edit, in their label colours, at the overlay opacity, without hidden labels.

**Paint in these planes** turns the panel into three planes you can paint
in with NiiVue's pen: the brush paints the selected label and the eraser
erases, at the brush size. After each stroke the voxels it changed are set
in the masks, as a stroke on a slice view would set them, and Undo takes it
back. The panel shows one label per voxel (with overlapping labels, the one
later in the list), and only the first 255 labels can be painted there.
NiiVue cannot paint on a tilted plane; use [the oblique view](#the-oblique-view)
for that. Untick the box to go back to the 3D rendering.

The volume is sent to the browser whole (as NIfTI with a fresh
header, so no file or DICOM header text goes with it), up to 64 million
voxels; a larger one gets a message in the panel and the slice views work as
usual. The panel needs WebGL 2; without it, or if its script cannot load, it
says so and the rest of the viewer is unaffected.

## A volume to look at: the `volume` display

For a question about a scan rather than a painting task (scan quality, a
finding present or absent, whether an automated segmentation is acceptable),
show the volume read-only with the `volume` display and ask with an ordinary
scheme beside it:

```yaml
instance_display:
  fields:
    - key: t1
      type: volume
      label: T1-weighted scan
      display_options:
        labelmap_field: aseg          # optional: an item field naming a label map
        labels:
          - {name: Left hippocampus, value: 17, color: "#dcd814"}
          - {name: Right hippocampus, value: 53, color: "#dcd814"}

annotation_schemes:
  - annotation_type: radio
    name: segmentation_ok
    description: Are both hippocampi segmented correctly?
    labels: ["yes", minor errors, major errors]
```

The display is the same viewer: three views, zoom and pan, window presets,
the readout, and `sequences`. It has no paint tools and stores nothing. With
`labelmap_field` the label map is drawn over the scan, each of `labels` from
its `value`, with the visibility, opacity and outline controls;
`labelmap_field` needs `labels`. `display_tags`, `allow_identifying_tags`,
`views`, `default_window` and `window_presets` work as on the scheme.

## Tracing skeletons

The **Skeleton** tool traces neurons and other branching structures as nodes
joined by edges, the model the SWC format stores. List it in `tools`:

```yaml
annotation_schemes:
  - annotation_type: volume_annotation
    name: trace
    description: Trace the neuron from the soma along each dendrite
    source_field: volume
    tools: [navigate, skeleton]
    labels:
      - name: soma
      - name: dendrite
      - name: axon
      - name: spine
        swc_type: 7
```

- A click adds a node of the selected label at that voxel, joined to the
  selected node, and the new node becomes the selected one. Clicking along a
  process therefore traces a path; change slices between clicks to follow it
  through the volume.
- A click on an existing node (on the slice shown) selects it. The next node
  joins it and starts a branch.
- <kbd>Esc</kbd> clears the selection. The next node then starts a new tree.
- <kbd>Delete</kbd> removes the selected node. Its children join its parent,
  or become roots if it had none. **Undo** (<kbd>Ctrl</kbd>+<kbd>Z</kbd>)
  brings it back.
- The **Size** slider sets the radius of the next node, in voxels.

Nodes within three slices of the one shown are drawn on each view, fainter
with distance, and the selected node has a white ring. The list under the
views counts the nodes and trees.

## Inputs

- **DICOMweb**: `dicomweb://<server>/studies/<StudyInstanceUID>/series/<SeriesInstanceUID>`,
  where `<server>` is a name under `dicomweb.servers` in the config (see
  [Series on a DICOMweb server](#series-on-a-dicomweb-server)).
- **DICOM**: a directory holding one series, either classic (one file per
  slice) or one multi-frame (enhanced) file, whose per-frame position,
  orientation, spacing and rescale come from its functional groups. Slices
  are ordered by position along the slice normal. Refused, with the reason: a
  directory with two series, or with more than one multi-frame file; missing
  or duplicated slices; slices with different orientations (a localizer left
  in the series); a gantry tilt over 0.5°, which `dcm2niix` resamples away;
  and `BurnedInAnnotation` YES. A DICOM SEG exported from a multi-frame
  source refers to that file's frames in the file's own order. Compressed
  series (JPEG, JPEG Lossless, JPEG-LS, JPEG 2000, RLE) are decoded by GDCM,
  which the `volumes` extra installs. A series whose compression no installed
  decoder reads is refused with its transfer syntax and the install command.
- **NIfTI**: `.nii` and `.nii.gz`, 3D or 4D (see [4D volumes](#4d-volumes);
  a 4D file with one volume is read as 3D).
- **MGZ / MGH**: FreeSurfer's formats (`T1.mgz`, `aseg.mgz`). Only the voxels
  and the affine are read.
- **NRRD**: a `.nrrd` file, or a `.nhdr` header with its data file beside it
  (in the same directory or below it). Raw, gzip, bzip2 and ASCII encodings;
  `space` RAS, LAS or LPS (a file that names no space is taken as LPS, as ITK
  and 3D Slicer take it), `space directions` and `space origin`, or
  `spacings` alone. A fourth axis with no direction (`none`) becomes the
  frames of a [4D volume](#4d-volumes). Data split over several files is
  refused. Key/value pairs and comments are not read.
- **MetaImage**: a `.mha` file, or a `.mhd` header with its data file beside
  it, raw or zlib-compressed (`CompressedData = True`). Positions are LPS, as
  ITK writes them; `TransformMatrix`, `ElementSpacing` and `Offset` give the
  geometry. Colour and vector images (`ElementNumberOfChannels` above 1) are
  refused.
- **Analyze 7.5**: the `.hdr` (or `.img`) of a header and data pair, read by
  nibabel, which also reads SPM's origin field. Analyze has no orientation field, so its x
  axis is taken as running right to left (radiological), as nibabel and SPM
  take it. A NIfTI pair (`.hdr`/`.img` with the NIfTI magic) is read as NIfTI.
- **MINC**: MINC 1 (NetCDF) and MINC 2 (HDF5, which needs `h5py`), read by
  nibabel, with world coordinates as MINC defines them (RAS). A 4D file's
  time dimension becomes its frames. ITK and SimpleITK write MINC positions
  without converting from their own LPS coordinates by default, so a MINC
  file from them shows flipped left to right and front to back; save the
  volume as NIfTI or NRRD from ITK instead.
- **Label maps** (`prefill_labelmap_field`): an integer volume (NIfTI or MGZ)
  on exactly the image's grid: same shape, and an affine within 0.001 mm.
  Each label's mask is the voxels holding its `value`; values no label has
  are listed in the status line and not loaded. A label map on another grid
  is refused with the reason and nothing is resampled, because resampling a
  label map moves the boundaries annotators are asked to check. FreeSurfer's
  outputs are in its 256-cubed `conformed` space, so bring them back onto the
  native scan first (`mri_vol2vol --regheader --interp nearest`, or
  `antsApplyTransforms -n NearestNeighbor`). As with an RTSTRUCT, pressing
  Next without editing saves the label map as the annotator's answer.
- **RTSTRUCT**: closed planar contours on the series' slices (axial, or the
  coronal or sagittal planes of a series acquired that way). ROIs are matched
  to labels by name (case-insensitive); unmatched ROIs are listed in the
  status line. A contour inside another on the same slice is a hole (the
  even-odd rule planning systems use). A voxel is filled when its centre is
  inside a contour or on it. Contours on planes that do not fall on a slice
  are skipped with a warning in the server log. The prefilled masks are
  shown at once and saved with the annotator's first save. Opening an item
  saves nothing, but pressing Next is a save: an annotator who moves on
  without editing accepts the starting contours as their answer, and they are
  stored and exported as that annotator's masks. To measure how much
  annotators change the contours, compare each export with the RTSTRUCT.
- **DICOM SEG**: named in `prefill_rtstruct_field` as an RTSTRUCT would be
  (Potato tells the two apart by the file's Modality). Segments are matched
  to labels by `SegmentLabel` (case-insensitive). A segment with no label of
  its own, or a generic one such as `Segment 3`, is matched by its
  `SegmentNumber` against a label's `value`; a named segment that names no
  label is listed as unmatched rather than matched by number. A FRACTIONAL
  segment is taken where its value is at least 0.5. The SEG must reference
  the item's DICOM series (its SeriesInstanceUID and frame of reference) and
  have the series' rows and columns; a SEG made on another series, or an
  item whose volume is not a DICOM series, is refused with the reason, and
  nothing is resampled. The page's status line calls the source an RTSTRUCT
  either way. Saving works as for an RTSTRUCT.

Every volume file is read into the same geometry as NIfTI: canonical RAS
orientation with the file's own affine. Masks, millimetre readouts, rulers
and exports therefore line up whichever format a volume arrived in, and a
`volume_nifti` export of a NRRD, MetaImage, Analyze or MINC volume is a
NIfTI label volume in that file's voxel order and affine.

### Series on a DICOMweb server

An item can name a series on a PACS or another DICOMweb server instead of a
folder in the media directory:

```yaml
dicomweb:
  servers:
    pacs:
      url: https://pacs.example.org/dicom-web
      token_env: PACS_TOKEN          # a bearer token, read from the environment
```

```json
{"id": "case_017", "volume": "dicomweb://pacs/studies/1.2.840.113619.2.55/series/1.2.840.113619.2.55.3"}
```

The first time someone opens the item, the server fetches the series with
WADO-RS (up to 2 GB, no redirects followed) and keeps it under
`<task_dir>/.potato/dicomweb/` (or `dicomweb.cache_dir`): outside the media
directory, and outside the output directory, which the data archive and the
backup sinks copy, since the files keep their patient headers. After that it
reads from there. It is read like a folder of DICOM files, with the
same tag filter and refusals, and the browser never contacts the PACS. Items
name a server, never a URL, so item data cannot send Potato to another
host. A series that no item names is refused, even with
`media_access: signed_in`, unless the caller is an administrator or holds
another role beyond annotating, so a signed-in account cannot use Potato to
read the rest of the archive.

```bash
# Items (JSON lines) for every series of a study, or every CT series:
potato dicomweb list config.yaml --server pacs --study 1.2.840.113619.2.55 > data/items.jsonl
potato dicomweb list config.yaml --server pacs --modality CT > data/items.jsonl
# Send exported DICOM SEG and SR files back (STOW-RS):
potato dicomweb push config.yaml --server pacs out/seg/*/*.dcm
```

The listed items' text is the modality and image count only: series
descriptions and patient attributes can identify someone.

### Starting from a model (MONAI Label)

A scheme can start each item from a [MONAI Label](https://monai.io/label.html)
model when the item names no RTSTRUCT or label map:

```yaml
monai_label:
  servers:
    local: {url: "http://127.0.0.1:8000"}

annotation_schemes:
  - annotation_type: volume_annotation
    name: spleen
    labels: [Spleen]
    prefill_model: {server: local, model: segmentation_spleen}
```

Opening an item sends its volume (as the 3D view gets it: NIfTI with a fresh
header) to the model's `infer` endpoint. The label map that comes back is laid
on the item like `prefill_labelmap_field`: each label takes the model's value
for the label of the same name (from the server's `/info/`), or its own
`value` when the model has no such name, and a map on another grid is refused.
The model runs once per item, and as with any starting point, pressing Next
without editing saves it as the annotator's answer. MONAI Label has no
authentication of its own beyond an optional token: name only servers on a
trusted network.

### Training the model as you annotate (MONAI Label)

`monai_label.loop` connects a study to a MONAI Label server. Potato puts the
study's volumes in the server's datastore, sends each item's label once it is
final, starts training every few labels, and can let the server's
active-learning strategy choose which item an annotator gets next.

```yaml
monai_label:
  servers:
    local: {url: "http://127.0.0.1:8000", token_env: MONAI_LABEL_TOKEN}
  loop:
    server: local
    model: segmentation_spleen
    train_after: 10          # train after every 10 labels sent
    train_params: {max_epochs: 50}
    strategy: random         # MONAI picks the next item

assignment_strategy: active_learning   # needed for strategy

annotation_schemes:
  - annotation_type: volume_annotation
    name: spleen
    labels: [Spleen]
    prefill_model: {server: local, model: segmentation_spleen}
```

**Images.** Each item's volume goes to the datastore under the item's id
(`PUT /datastore/image?image=<id>`). Potato sends the volume the way the 3D
view gets it: NIfTI in canonical orientation with a new header holding only
the voxels and the affine. The file the item names is never sent, so DICOM
tags and NIfTI description fields stay on the Potato server. An item's image
is sent before its first label. The item id is sent too, as the image's
id, so items whose ids hold an accession number or a patient ID put that
number on the MONAI Label server: give such items other ids. To send every image up front, run
`potato monai-label push-images config.yaml` or set
`push_images_on_start: true`. MONAI's local datastore names files after the
image id, so item ids may hold only letters, digits, `.`, `_` and `-`, and
must not start with `.`. Items with other ids are skipped, and the admin
status lists them.

**Labels.** With `trigger: fully_annotated` (the default) an item's label is
sent once `min_annotators` people have answered it. `min_annotators` defaults
to `num_annotators_per_item`, or 1 when that is unlimited. One answer is sent
as it is. Several answers are combined voxel by voxel, by majority vote, or
with `consensus: staple` by STAPLE (which needs three answers and falls back
to majority with fewer). When an adjudicator has decided an item, the
decision is sent instead and replaces anything sent before. An item waiting
in the adjudication queue is held until it is decided. With
`trigger: adjudicated` only adjudicated decisions are sent; this needs
`adjudication.enabled: true`.

The label is one label map on the same grid as the uploaded image. Each
label takes the model's value for the label of the same name (from the
server's `/info/`), or its own `value` when the model has no such name, as
with `prefill_model`. It goes to `PUT /datastore/label?image=<id>&tag=final`
with the method (`single`, `majority`, `staple`, `adjudicated`) and the
number of annotators, but no annotator names. If an answer changes after its
label was sent, the new label replaces it. A label identical to the last one
sent is not sent again.

**Training.** After every `train_after` labels sent (new or changed), Potato
calls `POST /train/<model>` with `train_params` as the body. If a training
task is already running, the count is kept and training starts after the
next label. `train_after: 0` (the default) leaves training to you:
`potato monai-label train config.yaml`, or
`POST /admin/api/monai_label/train` with the admin key.

**Choosing the next item.** With `strategy` set and
`assignment_strategy: active_learning`, each time an annotator is given new
work Potato asks `POST /activelearning/<strategy>` (`random`, `first`, or any
strategy the MONAI app defines) for an item. The item comes first in the
annotator's queue only if it is one they could be given anyway: in the
study, not finished, not already theirs, and under its annotator cap.
Otherwise the usual order applies, and the same happens when the server is
slow (`strategy_timeout`, 2 seconds by default) or answers with an error.
After an error Potato does not ask again for a minute. MONAI's strategies
pick among images in its datastore that have no final label, so push the
images first.

**Background work.** Saving an answer only adds a row to a queue in
`<task_dir>/.potato/monai_label.sqlite`. A background thread does the
uploads, with a timeout on every call (`timeout`, 120 seconds by default for
uploads). A failed upload is retried with growing delays (up to six tries),
except a client error such as HTTP 400, which fails at once. An
annotator's save never waits on MONAI Label, and its errors are not shown
to annotators.

**Status.** `GET /admin/api/monai_label` (admin key or an admin session)
lists how many images and labels were sent, are pending, waiting or failed,
the latest errors, which items wait and why ("1 of 2 annotators", "waiting
for adjudication"), the labels counted toward the next training run, the
last training start, MONAI's own training status (`GET /train/`), and the
active-learning counts. Add `?remote=0` to skip the call to MONAI.
`POST /admin/api/monai_label/push_images` and `/push_labels` queue every
item, with `{"force": true}` to send images again.

**From the command line.** `potato monai-label` works from the config and
the output directory, with the server running or stopped, and records what
it sends in the same queue file:

```bash
potato monai-label push-images config.yaml            # every item's volume
potato monai-label push-labels config.yaml            # every final label
potato monai-label push-labels config.yaml --items case_01 case_02 --force
potato monai-label train config.yaml
potato monai-label status config.yaml
```

The adjudication queue exists only in the running server's memory, so
`push-labels` cannot hold an item that is waiting for adjudication. Use
`trigger: adjudicated` if every label must come from an adjudicator.

| Key under `monai_label.loop` | Default | Meaning |
|---|---|---|
| `server` | required | A server named under `monai_label.servers` |
| `model` | required | The MONAI Label model whose label values are used and which is trained |
| `schema` | the only volume scheme | The `volume_annotation` scheme whose answers are sent; required when there are several |
| `trigger` | `fully_annotated` | `fully_annotated` or `adjudicated` |
| `min_annotators` | `num_annotators_per_item`, else 1 | Answers needed before a label is sent |
| `consensus` | `majority` | `majority` or `staple` for several answers |
| `train_after` | 0 (off) | Start training after this many labels |
| `train_params` | none | Body of `POST /train/<model>` |
| `strategy` | none | Active-learning strategy; needs `assignment_strategy: active_learning` |
| `strategy_params` | none | Body of `POST /activelearning/<strategy>` |
| `strategy_timeout` | 2 | Seconds to wait for the strategy (at most 30) |
| `timeout` | 120 | Seconds to wait for an upload |
| `push_images_on_start` | `false` | Queue every image when the server starts |

Potato checks the block when it loads the config and names each problem: a
server that is not listed, a missing model, `strategy` without
`assignment_strategy: active_learning`, `trigger: adjudicated` without
adjudication, or an ambiguous `schema`.

Servers come only from the config, tokens only from environment variables,
and redirects are not followed. Nothing from item data goes into a URL: the
item id is a query parameter, and the model and strategy names come from the
config. MONAI Label has no authentication beyond the optional token and its
documentation says to run it on a trusted network, so name only servers on
the same machine or network as Potato.

**Troubleshooting.**

- *Labels stay "waiting".* The admin status gives the reason. "1 of 2
  annotators" means `min_annotators` is higher than the number of people who
  have answered; "waiting for adjudication" means the item is in the
  adjudication queue.
- *"cannot be a MONAI Label image id".* The item id holds a character MONAI's
  datastore cannot use in a file name. Give the items plain ids.
- *"drawn on a volume of shape ...".* The volume file changed after the item
  was annotated. The label is not sent, because it would land on the wrong
  voxels.
- *The strategy never changes the order.* Check `active_learning.errors` in
  the status, and that the images are in the datastore
  (`potato monai-label status` shows the counts).

## What is stored

One JSON value per item:

```json
{"volume": "case_001_ct", "shape": [512, 512, 120], "labels": ["Lesion", "Bone"],
 "masks": {"Lesion": {"57": [261800, 14, 498, ...], "58": [...]}},
 "shapes": [{"label": "Lesion", "axis": "axial", "index": 57, "type": "box",
             "points": [[201.5, 310.0, 57], [240.0, 280.25, 57]]}]}
```

A traced skeleton adds `"skeleton": {"nodes": [{"id", "label", "position":
[i, j, k], "radius", "parent"}], "spacing": [di, dj, dk]}`, where `parent` is
another node's `id` or `null` for a root, and `spacing` is the voxel size.

Coordinates are voxel indices `(i, j, k)` in the volume's canonical RAS
orientation. Each mask slice is an axial slice `k`, flattened row by row (row
`j`, column `i`) and run-length encoded as alternating counts of 0s and 1s,
starting with 0s.

## Export

```bash
python -m potato.export -c config.yaml -f volume_nifti -o out/
python -m potato.export -c config.yaml -f dicom_seg -o out/
python -m potato.export -c config.yaml -f dicom_sr -o out/
python -m potato.export -c config.yaml -f dicom_rtstruct -o out/
python -m potato.export -c config.yaml -f swc -o out/
```

- `volume_nifti`: per annotator, `<item>__<schema>.nii.gz`, a label volume in
  the source file's voxel order and affine (0 is background, each label its
  `value`; uint8 when every value is 255 or less, uint16 otherwise),
  `labels__<schema>.json` mapping values to names, and
  `<item>__<schema>__shapes.json` with the boxes, and any polygons saved by
  2.13.0 or earlier. Works for both
  input kinds.
- `bids_dseg`: a BIDS derivative dataset: `dataset_description.json`, then
  per item and annotator
  `sub-<s>/[ses-<x>/]anat/sub-<s>[_ses-<x>]_desc-rater<N>_dseg.nii.gz`
  (the same label volume as `volume_nifti`) with a `_dseg.tsv` (index, name,
  color) and a `_dseg.json` sidecar (`Manual: true`, the source volume under
  `Sources`). The subject is the item's `bids_subject_field` (the item id when
  unset) and the session its `bids_session_field`. Annotators are numbered
  `rater1`, `rater2`, ... in sorted user-id order, and `raters.tsv` at the top
  of the dataset maps each number to its user id. User ids are often email
  addresses and a BIDS derivative is usually shared, so remove `raters.tsv`
  before sharing; the export's warnings say so too. `bids_desc: user_id`
  puts the user id itself in the file names instead. Entity values keep
  letters and digits only, so `ann_1` becomes `ann1`; two results that would
  share a name get a number on the second (`desc-ann12`), and the export says
  so in its warnings. With more than one volume scheme, `desc` starts with
  the scheme name.
- `dicom_seg`: per annotator, `<item>__<schema>.dcm`, a binary DICOM
  Segmentation with one segment per label that has voxels, referencing the
  source series. DICOM sources only. Each segment carries the label's coded
  concepts from its `dicom:` key, or SNOMED CT "Tissue" by default.
- `dicom_sr`: the same SEG plus `<item>__<schema>__sr.dcm`, a TID 1500
  measurement report with each segment's volume in mm³ and the annotator as
  observer.
- `dicom_rtstruct`: per annotator, `<item>__<schema>__rtstruct.dcm`, an RT
  Structure Set with one ROI per label that has voxels, in the label's colour,
  referencing the source series. DICOM sources only. Each slice's mask is
  written as closed contours on the series' own image planes, through the
  centres of its edge voxels: one around each region and one around each
  hole. Potato's RTSTRUCT prefill reads masks made of painted regions back
  voxel for voxel. A mask of scattered single voxels that touch only at their
  corners can trace contours that cross themselves; it comes back with a Dice
  of 0.9 or more. The annotator's user id is written in
  `StructureSetDescription`.

- `swc`: per annotator, `<item>__<schema>.swc` for each item with a traced
  skeleton. Each node is one `n T x y z R P` line, every parent before its
  children, a root's parent `-1`. `x y z` and `R` are the voxel position and
  radius times the voxel spacing, in the volume's units (millimetres for
  NIfTI and DICOM). `T` is the label's `swc_type`, else 1 for a label named
  `soma`, 2 for `axon`, 3 for `dendrite` or `basal dendrite`, 4 for
  `apical dendrite`, and 0 otherwise. The header comments name the source
  volume and the label types. A node is left out if it lacks three numeric
  coordinates, has an id another node already has, or lies more than a
  million voxels from the origin. A radius that is not a number of 0 or more
  is written as 1. The export's warnings list each node it changed. The
  export needs no extra packages.

Label codes, the SR's exact contents and how to read both back are in
[Clinical and Pathology Formats](../science/clinical_formats.md).

## Adjudication

With [adjudication](../../administration/adjudication.md) on, a volume item's
decision is made in the same viewer, editable, on the adjudication page:

- **Start from**: a majority vote of the readers (a voxel gets a label when
  more than half of them gave it that label), their STAPLE consensus (with
  three or more readers; it weighs each reader by how well they agree with
  the rest), or one reader's masks.
- **Reader outlines**: each reader's masks as an outline in their own
  colour, each with a checkbox to hide it.
- **Disagreement**: a heat map of the voxels some readers labelled and
  others did not, warmer where they split more evenly.

Edit the starting masks with the usual tools; the edited masks are the
decision. A decision left exactly as one reader painted it is recorded as
that reader's answer; anything else as the adjudicator's. The `volume_nifti`
export writes decisions under `adjudicated/`, and `bids_dseg` as
`desc-adjudicated` beside the raters' images.

A baseline scan can be shown below a follow-up with `compare` (see
[Comparing with an earlier scan](#comparing-with-an-earlier-scan)). Potato
does not register the two scans itself: the comparison follows the
crosshair through scanner coordinates, or through a registration the item
supplies.

## Agreement

The agreement report scores `volume_annotation` by 3D Dice per label between
each pair of annotators of an item: 2|A∩B| / (|A| + |B|). A pair where
neither painted a label is left out for that label rather than counted as
agreeing. Each pair is also scored in millimetres: the 95th-percentile
Hausdorff distance (HD95), the average symmetric surface distance (ASSD), and
the normalised surface Dice at `nsd_tolerance_mm`. It also gets the relative
volume difference and a lesion-wise detection F1. The voxel spacing comes
from the saved answer, or from the volume file for older answers; without
either, distances are in voxels and the report says so. Boxes and skeletons
are not scored. With three or more annotators on an item, STAPLE also
estimates each annotator's sensitivity and specificity per label against the
consensus.

## Limits

- The server renders each slice on request; very large volumes (thousands of
  slices of 1024×1024) load slowly the first time. The three most recently
  used volumes are kept in memory.
- Masks are binary per label; overlapping labels in a NIfTI export resolve
  to the later label in the scheme's list.
- Each label's mask is stored as run-length slices in the annotator's state,
  and every save sends all of them. The browser keeps them in that form too,
  expanding a slice only while it is painted. An undo step shares the slices
  it did not change. On a synthetic 256×256×256 volume with 110
  labels (3,702 labelled slices) the masks take about 2.4 MB in the browser
  instead of 243 MB, 30 undo steps add about 6 MB, and drawing every label on
  one slice takes about 3 ms. Load and save times on a real parcellation have
  not been measured.
- A 4D volume's frames share one set of masks; no fused PET/CT.
- A volume over 300 million voxels is refused when read, before its voxels
  are loaded; crop or downsample it first.

## Related

- [Deep Zoom & Tiling](deep_zoom.md), including whole-slide images
- [Image Annotation](image_annotation.md)
- [Export Formats](../../data-export/export_formats.md)
