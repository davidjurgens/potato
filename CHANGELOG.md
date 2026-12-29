# Changelog

All notable changes to the Potato annotation platform are documented in this file.

## [Unreleased]

## [2.16.6] - Science Annotation Types, Driving Datasets and Model Validation

### Added

- **Typed math answers (`math_input`).** A math field (MathLive, MIT,
  vendored and loaded only where the question is) in which `x^2/3` becomes a
  fraction with a power as you type, with an on-screen keyboard on touch
  screens. The answer is stored as LaTeX. Given a key in an item field or
  the scheme, which the page never receives, the CSV, TSV, Parquet and
  JSONL exports score each answer 1 or 0 (`<name>.correct`; blank when
  unanswered), comparing by value (`numeric`) or as normalised LaTeX in
  which `\frac12` matches `\frac{1}{2}`. If MathLive cannot load, a plain
  LaTeX box takes its place
  ([math](docs/annotation-types/text/math.md#typed-answers-in-a-math-field)).
- **Graph annotation (`graph_annotation`).** Shows the graph stored in an
  item (node-link JSON, as NetworkX writes it) with Cytoscape.js (MIT,
  vendored, loaded only where the scheme is). Annotators label nodes and
  edges from configured label sets and can add the edges a graph is missing.
  A list of every node and edge, with a menu of labels each, sets the same
  labels and adds edges from the keyboard. Example: relation-extraction review in
  `examples/advanced/graph-annotation/`
  ([graph annotation](docs/annotation-types/structured/graph_annotation.md)).
- **Graph formats for `graph_annotation`.** Items can hold a graph as
  node-link JSON, Cytoscape.js JSON, JSON Graph Format, GraphML, GEXF, GML,
  Graphviz DOT, Pajek or a CSV/TSV edge list, inline or as a path to a file in
  the project (up to 5 MB); the format is detected, or set with
  `graph_format`. A new
  `graph` export writes each annotator's graph in GraphML, GEXF, GML, DOT,
  node-link, Cytoscape and JGF JSON and CSV, with the labels and added edges
  as attributes beside the input's own, plus `element_labels.csv` and
  `element_votes.csv` (labels per element across annotators). The page gains
  a node search and a details panel showing the selected element's
  attributes, and arrows follow the input's own direction unless the scheme
  sets `directed`.
- **Phylogenetic trees (`phylo_tree`).** Draws the Newick tree in an item
  with phylotree.js (MIT, vendored with underscore, loaded only where the
  scheme is). Annotators label branches by clicking them or their tip
  names, or from a list of tips and clades. The answer holds the labels and
  the tree with them written in as `{label}`, the form HyPhy's `--branches`
  reads. Example: foreground branches for a selection test in
  `examples/advanced/phylo-tree-selection/`
  ([phylogenetic trees](docs/annotation-types/science/phylogenetic_trees.md)).
- **Web session replays (`web_replay`).** Replays an rrweb recording of a
  browsing session with rrweb-player (MIT, vendored) and lets annotators
  mark stretches and moments with labels, for usability coding or web agent
  review. The recorded page is rebuilt without its scripts, in a frame whose
  policy keeps it from fetching anything from the recorded site unless the
  scheme allows it. Example: `examples/advanced/web-replay/`
  ([web session replays](docs/annotation-types/multimedia/web_replay.md)).
- **Sequence alignments (`sequence_alignment`).** Shows a multiple sequence
  alignment (FASTA or Stockholm) with EMBL-EBI's Nightingale MSA component
  (MIT, vendored) and lets annotators mark labelled regions, a range of
  sequences by a range of columns, with two clicks or from menus. Long
  alignments are shown a window of columns at a time. Example:
  `examples/advanced/sequence-alignment/`
  ([sequence alignments](docs/annotation-types/science/sequence_alignments.md)).
- **Music scores (`music_score`).** Engraves a score held in an item (MEI,
  MusicXML, ABC or Plaine & Easie) with Verovio and lets annotators select
  notes, a range across staves, or a measure, and label the selection, with an
  optional comment such as Roman numerals. A recording can play under the
  score, and the notes sounding at each moment are marked. Verovio (LGPL-3.0, 8 MB) is not
  shipped: `potato vendor fetch verovio` installs it, and a config that needs
  it names that command until it is installed. Example:
  `examples/advanced/music-score/`
  ([music scores](docs/annotation-types/multimedia/music_scores.md)).
- **Three survey instruments: MFQ-2, PCL-5 and IPIP-NEO-120.** The MFQ-2 is
  the six-foundation successor to the MFQ, under CC BY 4.0. The PCL-5 and the
  IPIP-NEO-120 are public domain; the IPIP-NEO-120 records its 30 facets
  beside the five domains. Wording, keys and citations come from the
  developers' own forms and papers
  ([survey instruments](docs/advanced/survey_instruments.md)).
- **Published translations of survey instruments.** `instrument_language`
  on a phase shows the TIPI (de, it, ja, pt-PT, ru), the WHO-5 (de, it, ja,
  pt-PT, ru, zh-Hans) or the MFQ-2 (ar, es, fr, ja, ru, zh-Hans) in that
  language. Each translation records its own licence, translators and
  validation paper, and keeps the original's question and option names, so
  answers in different languages score alike. A phase whose instrument lacks
  the language does not validate
  ([translations](docs/advanced/survey_instruments.md#translations)).
- **Vega-Lite charts (`vega_chart` display).** Draws a Vega-Lite or Vega
  specification held in an item, for judging generated charts with the
  ordinary schemes. The chart runs in a frame sandboxed to scripts only,
  under a policy that allows no network connections, so a specification can
  reach neither the page nor the network; data must be inside it. Vega 6.4.3
  and Vega-Lite 6.5.0 (BSD-3-Clause) are vendored. Example:
  `examples/advanced/chart-review/`
  ([Vega-Lite charts](docs/annotation-types/structured/vega_charts.md)).
- **`layout: {columns: full}`** spans a question or display block across the
  whole row, however many columns the page has
  ([form layout](docs/configuration/form_layout.md#column-spanning)).
- **Survey instrument licences and provenance.** Every instrument in the
  library records its licence (terms, commercial use, whether permission is
  needed, and where that is stated) and what its wording was checked
  against. When a study uses an instrument that is proprietary, needs
  permission or is non-commercial only (e.g. GHQ-12, the PSS, the WHO-5,
  GSS question wording), the server says so at startup and `potato
  validate` lists it under NOTES, without failing `--strict`
  ([survey instruments](docs/advanced/survey_instruments.md#licences)).
- **Pictorial radio options.** A radio label can carry an `image` and an
  `image_alt`, for response formats that are pictures; the IOS scale now
  shows its seven circle pairs
  ([radio](docs/annotation-types/schemas_and_templates.md)).
- **Model validation report.** The `model_validation` export scores a model
  run (the predictions in the items' data, or a training run's predictions
  with its training items left out) against every person who labelled the
  same items, and the people against each other as the ceiling. It reports
  accuracy and the gap to the ceiling, per-class precision, recall and F1
  with the confusion matrix, average precision for scored boxes, the music
  measures for music tiers, calibration (ECE, Brier, reliability bins), 95%
  bootstrap intervals, slices by an item field, and a paired comparison of
  two runs. The admin dashboard shows it as **Model validation**
  (`/admin/model-validation`, and `/admin/api/model-validation/runs` for the
  runs)
  ([model review](docs/ai-intelligence/model_review.md#scoring-a-model-against-annotators)).
- **Text spans in model validation and the labelling engine.** A `span`
  scheme is now scored. An item counts as a match when the model marked the
  same spans as the person, and the report adds span precision, recall and
  F1, exact and overlapping (same label), overall and per label, next to the
  people's F1 against each other. Predictions are `{"start", "end", "label"}`
  lists, or spaCy and Hugging Face pipeline output. The labelling engine
  reads people's spans and adjudicated spans, so engine contracts and
  certificates now cover span schemes that were listed as unsupported
  ([contracts](docs/labeling-engine/contracts.md)).
- **Training runs as labelling-engine sources.** A `trained` source with
  `options.run_id` makes a finished training run a labeller for every scheme
  it was trained on, not only one-of-n questions: boxes, masks, segments,
  cuboids, agent traces, numbers, multi-label answers and text spans. The
  model predicts on inputs built as its training inputs were, and its
  answers are scored the way people's answers are
  ([configuration](docs/labeling-engine/configuration.md#sources)).
- **Point-cloud sequences in world coordinates.** A sequence item can carry
  one ego pose per frame (beside `frames`, or in the field `pose_field`
  names): 4 x 4 or 3 x 4 matrices, or nuScenes-style translation and
  rotation. The viewer moves every frame into the world frame, so a parked
  car stays put and interpolation follows the road, and `accumulate_frames`
  shows earlier frames' points dimmed under the current one. The camera
  panels and the KITTI tracking export move boxes back into each frame's
  sensor frame ([point clouds](docs/annotation-types/spatial/point_cloud.md#world-coordinates-ego-poses)).
  A camera's image can be a list with one picture per frame, and the camera
  panel follows the frame ([calibration](docs/annotation-types/spatial/calibration.md#sequences-a-picture-per-frame)).
- **nuScenes import and LAZ.** `potato import` reads a nuScenes folder from
  its JSON tables (no devkit): each scene becomes a lidar sequence with ego
  poses, its boxes as tracks in global coordinates, and its cameras with a
  picture per frame; `--nuscenes-labels detection` maps categories to the ten detection
  classes ([point clouds](docs/annotation-types/spatial/point_cloud.md#importing-nuscenes)).
  nuScenes `.pcd.bin` scans are read, and LAZ is read with the new `lidar`
  extra (`pip install 'potato-annotation[lidar]'`).
- **Orthomosaics in map coordinates.** The `image_geojson` export takes shapes
  drawn on GeoTIFF orthomosaics (deep zoom, rotated boxes) to GeoJSON in
  EPSG:4326 through each picture's georeferencing tags, read without decoding
  the raster; a new `geo` extra installs pyproj for projected CRSs
  ([orthomosaics and aerial LiDAR](docs/annotation-types/spatial/orthomosaics.md)).
- **Gene model curation.** A new `gene_model` scheme: each item is a
  locus, and the annotator takes a predictor's model (from genome-wide GFF3
  or GTF files, or the item), edits it (exon edges that snap to splice sites
  and to the other models' exon ends, added, split and joined exons, the
  coding region, the strand, isoforms) or answers "no gene here". The
  server checks each isoform as it changes: splice-site dinucleotides,
  start and stop codons, stops inside the coding region, the reading frame
  and the protein's length. Exon edges snap to RNA-seq junctions (BED or
  STAR), and each answer keeps the history of its edits. A `genome_locus`
  display on the page follows the editor's view. `/admin/iaa` compares
  curators' models at gffcompare's six levels, and each predictor is a run
  in the model validation report, scored against the curators.
  `potato gene-loci` builds a project from a genome and several predictors'
  GFF files, queueing loci by how much the predictors disagree, AED and
  BUSCO genes they missed. The `gene_model_gff3` export writes the curated
  models with who curated them, from which predictor and version, and how
  many edits, and `gaf` writes curators' GO terms as GAF 2.2
  ([gene models](docs/annotation-types/science/gene_models.md)).
- **Drone flight metadata.** `potato flight` reads DJI SRT sidecars and photo
  EXIF/XMP and adds each item's position, altitude and a GeoJSON of its flight
  path and camera footprints, which a `geo_annotation` scheme shows through
  `basemap_field` and model validation can slice by
  ([drone flight metadata](docs/tools/flight_metadata.md)).
- **Waymo Open Dataset import.** `potato import` reads Waymo Open Dataset v2
  perception segments from their Parquet files, without the Waymo toolkit or
  TensorFlow. Each segment becomes a lidar sequence in world coordinates. The
  range images are converted to points (all five lidars, first or both
  returns, with the top lidar's per-pixel poses), boxes become tracks, and
  the five cameras come with their distortion and a transform per frame. The
  conversion, projection and boxes were checked against the toolkit's own
  output on a synthetic segment, which is now a test fixture
  ([point clouds](docs/annotation-types/spatial/point_cloud.md#importing-the-waymo-open-dataset)).
- **Drone and aerial dataset import.** `potato import` reads DOTA (rectangles
  as rotated boxes, other shapes as polygons, `difficult` kept), VisDrone DET
  and VID/MOT, and UAVDT, with tracks kept per box as the MOT import keeps
  them ([CV format matrix](docs/data-export/format_matrix.md#importing)).
- **Rotated boxes on video tracks.** `tracking_options.tools: [rotated_bbox]`
  draws boxes with a turn handle (Q and E turn the selected one), the angle
  interpolated the short way round; agreement compares them as polygons. New
  exports: `dota` (images and video tracks) and `yolo_obb_video`; `mot`
  writes the enclosing upright box
  ([video annotation](docs/annotation-types/multimedia/video_annotation.md#rotated-boxes)).
- **AMOTA for point-cloud sequences in model validation.** A model's tracks
  are scored with the nuScenes tracking score beside the detection measures
  ([model review](docs/ai-intelligence/model_review.md#3d-boxes)).
- **Automatic track checks for point-cloud sequences.** A "Check tracks"
  button lists size drift, heading flips, jumps, split tracks and empty boxes
  in the current answer, each linked to its frame; an admin endpoint runs the
  same checks over every saved answer for review
  ([point clouds](docs/annotation-types/spatial/point_cloud.md#checking-tracks)).
- **ROS 2 recordings import from MCAP.** `potato import` reads a `.mcap`
  file or a ROS 2 bag folder: PointCloud2 messages become lidar sequences,
  `/tf`, `/tf_static` and an optional odometry topic give each sweep its
  ego pose, and image topics with a `CameraInfo` become per-frame camera
  pictures with calibration
  ([point clouds](docs/annotation-types/spatial/point_cloud.md#importing-ros-2-recordings-mcap)).
  Needs the `lidar` extra.
- **Argoverse 2 import.** `potato import` reads Argoverse 2 sensor logs from
  their Feather tables: sweeps in place with city-frame ego poses, tracks
  from `annotations.feather`, and the ring cameras with calibration. The
  point-cloud viewer now reads Arrow/Feather tables with x, y, z columns
  ([point clouds](docs/annotation-types/spatial/point_cloud.md#importing-argoverse-2)).
- **Point-cloud sequences train 3D detectors, and predictions come back as
  tracks.** `external-3d` now trains on each frame of a sequence (the frames
  of a drive stay in one split; boxes go into each frame's sensor
  coordinates), and links the predicted boxes into tracks with a
  constant-velocity tracker, in world coordinates when the sequence has ego
  poses, so write-back prelabels a sequence with tracks
  ([model training](docs/ai-intelligence/model_training.md#external-3d)).
- **nuScenes-style scores for 3D boxes in model validation.** Centre-distance
  mAP at 0.5 to 4 m, translation, scale and orientation errors, and NDS over
  those errors, with sequences scored frame by frame
  ([model review](docs/ai-intelligence/model_review.md#3d-boxes)).
- **HOTA in the tracking agreement report.** Point-cloud sequences and video
  tracks now report HOTA with its detection (DetA) and association (AssA)
  parts beside MOTA and IDF1. A low DetA means the annotators boxed different
  things; a low AssA means they linked the same boxes into different tracks
  ([point clouds](docs/annotation-types/spatial/point_cloud.md#sequences)).
- **ASAM OpenLABEL.** The `openlabel` export writes 3D boxes and tracks as
  OpenLABEL 1.0 JSON, with each frame's lidar-to-world transform for
  sequences with ego poses, and `potato import` reads OpenLABEL back,
  including other tools' Euler-angle cuboids
  ([export formats](docs/data-export/export_formats.md#asam-openlabel-openlabel)).
- **Validating a model, as a guide.** `docs/guides/validate-a-model.md`
  walks through getting a model's answers into a study, having people label
  the same items, and reading the validation report. The report also takes
  `engine:<source version>`, a labelling-engine source's predictions, as a
  run ([validating a model](docs/guides/validate-a-model.md)).
- **`potato serve-model`.** Serves a finished training run over HTTP with a
  bearer token, speaking the labelling engine's endpoint protocol, so any
  program or another Potato study can call it. A random share of requests
  (`--sample-rate`), and every answer under `--low-confidence`, is kept as an
  annotation item with the model's answer as its prelabel and its chance of
  having been kept. The validation report weights those items back to all
  traffic (`served`, per model revision)
  ([serving a trained model](docs/ai-intelligence/serve_model.md)).
- **Model review audit.** The `model_review` strategy now mixes a random
  sample of the prelabelled items and of the items with no prediction into
  its least-confident-first queue (`model_review.audit_rate`, `empty_rate`,
  `audit_share`, `seed`). `/admin/model-review` scores the sample from the
  answers reviewers save: the model's accuracy on each pool with a 95%
  interval, the project-wide accuracy, and for boxes, segments and spans how
  many of the model's objects were kept, relabelled or deleted and how many
  it missed, scaled to the whole project. It also lists the items where
  reviewers disagree with the prelabel or with each other
  ([model review](docs/ai-intelligence/model_review.md#the-audit-accuracy-without-the-worst-first-bias)).
- **Models served elsewhere as labelling-engine sources.** A `kind:
  endpoint` source asks a model over HTTP: your own server, speaking a
  two-route JSON protocol (`/v1/info`, `/v1/predict`), or Roboflow, a Label
  Studio ML backend, CVAT Nuclio, Hugging Face Inference or an OpenAI vision
  model through the training bridges. A server that reports a different
  model revision from the configured one is refused
  ([serving a model](docs/labeling-engine/endpoint-protocol.md)).
- **Music annotation.** A tiered tier with `music_role: beat`, `chord`,
  `key` or `segment` becomes a beat, chord, key or section tier. On a beat
  tier, pressing `b` or `d` places a beat or downbeat at the playhead, a
  click sounds on each beat as it plays, and Shift points −10 ms / +10 ms
  moves the whole tier. Chord and key tiers check Harte and key symbols as
  they are typed and on save. `potato import` reads JAMS, allin1 JSON and
  `.beats` files as pre-annotations. The new `jams`, `mirex_lab` and
  `music_eval` exports write JAMS files, lab files, and the model's scores
  against each annotator and between annotators. Those scores are beat,
  downbeat and boundary F-measures, plus mir_eval's chord, continuity and
  pairwise measures with the new `music` extra
  ([music annotation](docs/annotation-types/multimedia/music_annotation.md)).
- **Tap keys and click on any point tier.** A point tier's labels take a
  `key` that places a point at the playhead, and `click: true` plays a
  click on each point during playback
  ([tiered annotation](docs/annotation-types/multimedia/tiered_annotation.md#tap-keys-click-and-shift)).
- **Rotated bounding boxes.** A `rotated_bbox` image tool (key `o`): drag a
  box, then turn it with the rotation handle or `,` / `.` (Shift for 15°).
  Stored as `{cx, cy, width, height, angle, aspect}`. CVAT exports it as a
  `<box>` with `rotation`, and CVAT boxes with a rotation import as rotated
  boxes. An export with any rotated box writes YOLO-OBB labels. COCO, LabelMe,
  Cityscapes and V7 Darwin write the four corners, and Pascal VOC writes
  the axis-aligned extent. Agreement and gold grading compare the corner
  polygons in pixels. A rotated box needs numbers for its centre, size and
  angle (a missing `angle` is 0); a box with `angle: null` or `"30"` is
  skipped with a warning rather than read as 0 or 30
  ([image annotation](docs/annotation-types/multimedia/image_annotation.md#rotated-boxes)).
- **Low-confidence ASR words.** `audio_dialogue` takes
  `highlight_low_confidence: 0.6`. Words under the threshold get a wavy
  underline with their score on hover, and turns under it get an `ASR 55%`
  badge. Span offsets do not change
  ([audio dialogue](docs/annotation-types/multimedia/audio_dialogue.md#low-confidence-words)).
- **Block on gold-standard accuracy.**
  `gold_standards.accuracy.on_below_threshold: block` stops an annotator
  whose gold accuracy falls under `min_threshold`, the same way a failed
  attention check does: the session ends, their assignments return to the
  pool, crowd workers get the failure code, and a
  `quality.gold_accuracy_blocked` webhook fires. `flag`, the default,
  keeps the current behaviour. A block stands if the setting is later
  turned off
  ([quality control](docs/workflow/quality_control.md#blocking-on-gold-accuracy)).
- **Unblock an annotator.** A blocked annotator's row in the admin
  dashboard's Annotators tab has an Unblock button, also available as
  `POST /admin/api/user/<username>/unblock` (`manage_users`). It lifts an
  attention-check or gold-accuracy block, reopens the annotator's task, and
  counts failures and gold accuracy for blocking from that point on,
  keeping their results on record. Before this, nothing could lift a block, so a wrong gold label
  permanently stopped everyone who answered it correctly
  ([lifting a block](docs/workflow/quality_control.md#lifting-a-block)).
- **"None of these apply" on a multiselect.** `nothing_option: true` (or a
  string for its text) gives a multiselect a checkbox that records "none of
  these labels apply" apart from the labels. Without it, an annotator who
  ticks nothing looks the same as one who skipped the question. Ticking the
  box unticks the labels and clears the "Other" text, and a ticked box answers
  `required: true`. A save to an annotation item, from the page or MCP, does
  not store a label and the box together. Judge calibration, model validation and the
  consensus export score it as an empty answer, and `mean_jaccard` and
  `alpha_masi` count it as an empty set. Paper Mode does not read it yet. A
  multiselect without the option is unchanged
  ([multiselect](docs/annotation-types/schemas_and_templates.md#3-multiple-choice-multiselect)).

### Changed

- **Everyone signs in again once after upgrading.** Servers that share
  sessions behind a load balancer must mount the output folder at the same
  path on every server.
- **`alert_time_each_instance` and top-level `max_session_seconds` are named
  at startup as settings that do nothing.** Only the Potato 1.x annotation page
  warned annotators about time spent on an item, and no code reads a top-level
  session limit. The reference described both as working. Both were also
  type-checked, so a quoted value such as `"30"` stopped the server. They are
  now accepted with a warning and no type check, and the examples no longer
  set `alert_time_each_instance`. Because the examples used to set it, many
  configs inherited it: `potato validate --strict` fails on such a config
  until the key is removed. The time limit for a conversation with an agent,
  `agent_proxy.sandbox.max_session_seconds`, is unchanged.
- **`instance_masks` is no longer listed as an `image_annotation` option.**
  No code ever read it. `mask_mode: instance` is the setting that keeps
  objects of one class apart. A config that still sets `instance_masks` now
  gets the usual unknown-key warning.
- **`arc_position` accepts only `above`.** Arcs on `span_link` and
  `event_annotation` have always been drawn above the text. The span-linking
  guide also listed `below`, which drew the arcs above anyway and turned off
  `multi_line_mode`. Any other value now logs a warning and is treated as
  `above`.
- **Survey instruments corrected against their sources.** A check of all 55
  instruments against the developers' forms, papers and the national
  surveys' questionnaires changed several of them:
  - The eight demographic modules (ACS, ANES, ESS, GSS, HRS, IPUMS, MIDUS,
    WVS) now ask their source's questions word for word, with full category
    lists and the source's skip patterns, and gain 131 questions between
    them. Questions the source does not ask the respondent are gone:
    `acs_disability`, `acs_health_insurance` (now the source's separate
    items), `anes_age`, `anes_region`, `ess_agea`, `ess_gndr`, `ess_partner`,
    `gss_age`, `hrs_age`, `hrs_health_insurance`, `hrs_income_category`,
    `hrs_sex`, `hrs_wealth_category`, `ipums_hispan`, `ipums_incwage_category`,
    `ipums_nchild`, `midus_age`, `midus_born_us`, `midus_sex`, `wvs_age`,
    `wvs_sex` and `wvs_town_size`. ANES, ESS, GSS, HRS and WVS ask year of birth
    instead of age; `acs_age` and `ipums_age` are now number fields. Most
    questions that kept their names have new options or a new type (e.g.
    `anes_education` 6 to 17 options, `gss_income` 7 to 26, `midus_income`
    8 to 47; race is now a multiple choice in every module that asks it;
    income, hours and children are typed numbers where the source asks for
    one), so old and new answers do not share codes. Do not switch a study
    that is collecting data to the new modules part way through. Each
    module's `adaptation_notes` lists its differences from the source.
  - `rwa` is Altemeyer's 2006 scale, with its two unscored warm-up items.
    `rwa-short`, whose items traced to no published form, is now the 6-item
    Very Short Authoritarianism scale (Bizumic & Duckitt, 2018).
  - `political-efficacy` is the four ANES 2020 items; it had one item twice
    and its subscales swapped.
  - The MFQ's catch items no longer say "(catch trial)" to respondents, and
    the MFQ-20's two catch items are restored.
  - Score bands that no source publishes were removed (e.g. GSE and PSS,
    whose developers say there is no cut-off). Every band kept names its
    source.
  - Many scales now show every response anchor the source labels, and a few
    items were corrected word for word (PSS-10 item 9, SDO7(s) items 5 and 8,
    GRiPS item 7). Stored values are unchanged.
- **Export names.** Files, folders and label arrays named after a username,
  item id or scheme in the signal (`bids_events`, `edf_annotations`,
  `wfdb_atr`), volume, pathology, bioacoustics, interlinear, microscopy and
  cultural domain exports now follow the rule the other exports use: letters
  of every script stay, `@` and `+` stay in usernames, and a name that had
  other characters replaced gets a short hash. `a.b@lab.org` gives
  `a.b@lab.org`, where most of these wrote `a.b_lab.org`, and item `night/01`
  gives `night_01_8370a2aa` instead of `night_01`. Export to an empty folder,
  or files under the old names stay beside the new ones.
- **More export names keep every script.** The TEI, ego network, mask,
  LabelMe, Darwin, ELAN (`eaf`), Praat (`textgrid`) and CoNLL exports now name
  files the same way, and the shared rule also keeps combining marks:
  `हिंदी` and vowelled Arabic stay as written, where they had become `ह_द_`
  plus a hash. A name not in Unicode NFC form gets a hash (macOS treats the
  two spellings of `café` as one file), and a name longer than 100 bytes is
  cut and hashed so that it fits the 255-byte limit. Some Latin names change
  too: in the ELAN and Praat exports an item id keeps its dot (`item.1`, which
  was `item_1`), a scheme name with a space gets a hash (`speaker turns` gives
  `speaker_turns_48597fea`) and an email username stays as written; a TEI
  item id or source file name with a space gets a hash (`my doc.txt` was
  `my-doc.xml`); and any name over 100 bytes, ASCII included, is cut and
  hashed. A script that looks for files under the old names needs updating.
- **Project importers keep non-Latin file names in item ids.** The
  pathology, IIIF, PAGE XML, TEI and web annotation importers now keep letters of
  every script in the ids they make from file and record names, so
  re-importing such a project gives `肺` where it gave `slide-2`. A name
  longer than 80 characters, or one with no letters or digits (emoji only),
  now ends in a short hash instead of being cut or numbered.
- **Survey importers keep non-Latin question titles.** The Qualtrics,
  REDCap, LimeSurvey, SurveyJS, XLSForm, Beiwe and Network Canvas importers named a
  question in Arabic, Chinese or Hindi `q`, `q_2`, `q_3` in turn, and a
  randomizer factor `factor`, `factor_2`. Names now keep letters of every
  script (`العمر`, `年龄`), so re-importing such a survey gives different
  question names. Accented Latin letters are kept too, so a Spanish, French
  or German survey also gets new names (`Edad (años)` was `Edad_a_os` and is
  now `Edad_años`; `Größe` was `Gr_e`), and answers saved under the old names
  no longer match them. Names in plain ASCII letters do not change.
- **Description length counts Chinese, Japanese and Thai.** The
  `description_fit` check in video annotation counted the text between
  spaces as words, so a Chinese description was one word and always fit.
  A Chinese or Japanese character now counts as half a word and a Thai, Lao,
  Khmer or Burmese letter as a third, so the speaking time and the `words`
  stored with the answer change for those languages
  ([video annotation](docs/annotation-types/multimedia/video_annotation.md)).

### Fixed

- **LangSmith traces with a step that has no children.** LangSmith writes
  `child_runs: null` for such a run. When the step was itself a chain, for
  example a `RunnablePassthrough`, the `langchain` converter raised a
  `TypeError` and nothing in the file was converted. It now converts them,
  and also accepts `extra: null`.
- **Locking a multiselect no longer stops the annotator.** After a multiselect
  with `lock_after_answer` was locked, the page asked the server to clear it
  on every save. The server refused, so answers to the item's other questions
  were not stored and **Next** did nothing.
- **"Lock in answer" and conditional questions work with a `layout`.** Placing
  the questions in the grid moved each one out of the wrapper that
  `lock_after_answer` or `display_logic` renders around it. The lock button
  stayed disabled after an answer, and a conditional question was visible from
  the start. The wrapper now moves with its question and takes its place in the
  grid. A page with a pairwise question had the same fault with
  `lock_after_answer`. A hidden conditional question no longer leaves an empty
  cell in the grid: the questions after it move into its place, and move back
  when it appears.
- **Conditional and lockable questions keep their width on a page without a
  `layout`.** The wrapper that `display_logic` or `lock_after_answer` renders
  around a question shrank to about 100px, and a hidden conditional question
  still held a slot and a gap in its row. The wrapper now takes the question's
  own width, and a hidden question takes no space. For users who ask their
  system for reduced motion, a hidden `phylo_tree` or `sequence_alignment`
  question had no width while the page loaded, so it was drawn at its minimum
  size when it appeared; it now fills its card.
- **Annotators who finished get items added later.** Someone who had answered
  everything saw the end page from then on, even after new items arrived. On
  their next visit they now go back to annotating if an item can be assigned
  to them. Annotators who were blocked, screened out or failed training, who
  were given a completion code or platform credit, or who are at their limit
  stay finished
  ([data directory](docs/configuration/data_directory.md#annotators-who-already-finished)).
- **An annotator who comes back does not see the post-study pages again.**
  Someone sent back to annotating, by rework, by items added later or by a
  calibration round, went through the post-study pages a second time when they
  finished. They now go straight to the completion page. Because the post-study
  pages may change how someone reads the task, the export marks what they
  answer after coming back: `after_poststudy` is `new` for an item first
  answered since, `revised` for one whose answer changed since, and `no` for
  one left as it was
  ([after the post-study pages](docs/data-export/export_formats.md#after-the-post-study-pages)).
- **Previous on the first post-study page goes back to the items.** With
  `allow_phase_back_navigation: true`, Previous took the annotator to the items
  and straight back to the post-study page, because every item was already
  done. They can now look over and change their answers, and Next on the last
  item returns to the post-study pages.
- **A restart keeps annotators' queues with `data_directory`.** The directory
  was loaded after the annotators, so every restart emptied their queues and
  forgot who had answered its items. An annotator could be given an item they
  had already answered, or one that already had all its annotators.
- **`/api-frontend` and `/span-api-frontend` are removed.** Both rendered
  page templates that were never part of Potato, so they failed on every
  request.
- **Stratified judge calibration works on multiselect and span schemas.**
  Without `stratify_by`, the calibration sample is stratified on the judge's
  labels for the first schema. For multiselect and span those labels are
  lists, which raised a `TypeError`: the error went only to the log, no sample
  was drawn, and the report scored every item instead. A `stratify_by` field
  that holds a list or a dict failed the same way. Span labels are stratified
  on their label names, not their offsets or confidence. Each stratum gets a
  share of the sample in proportion to its size, so a stratum whose share comes
  to less than one item may get none in a given sample; which strata those are
  changes with the seed.
- **The image entrypoint reports a failed bundle download.** It relied on
  curl's exit code, and the curl in macOS 27.3 exits 0 after a failed
  transfer when `--retry` is given. With such a curl, a bad
  `POTATO_BUNDLE_URL` gave a `tar` error in place of "could not download the
  project bundle", and a tarball left behind by an earlier start that stopped
  before extracting it was installed instead. The entrypoint now deletes any
  old tarball before the download and checks that the new one arrived.
- **Judge calibration reads wrapped replies.** A string reply with its JSON in
  a code fence, after a `<think>` block or inside prose was not read. Radio
  and likert draws counted as failed, and multiselect and span draws as
  "nothing selected", which for multiselect could give an empty prediction
  with confidence 1.0. Run a calibration again if its judge replied that way.
- **Attention checks start in the in-browser runner (Pyodide).** Potato
  created the study's assistance secret with a hard link, which Pyodide's
  filesystem does not support, so setup failed with a 500. Where hard links
  are not available, the file is now created directly, still only if it does
  not exist yet.
- **Boxes no longer disappear when an annotator returns to an image.** If the
  photo took longer to load than the page took to settle its layout (about
  150 ms), the resize replaced the saved shapes with an empty answer before
  they were drawn. The image opened blank, and the next save stored the empty
  answer. This affected every shape and mask of `image_annotation`.
- **In-context labeling, Solo Mode and the labeling engine read a model's
  label as the LLM judge does.** Each had a matcher of its own, so one reply
  could name a label in one feature and nothing in another: "4.0" was the
  rating `4` to the judge and no answer to the labeling engine, and only the
  judge ignored direction marks around Arabic text or `_` between words. All
  four now use the judge's rules. When a reply that is not JSON is
  searched for a label, a `-` that starts a list item or sits between two
  numbers ("3 - 5") no longer counts as the label `-`.
- **The LLM judge no longer records a label the model did not give.** A reply
  that was not exactly a label was matched on any shared text, in label order,
  so "Incorrect." was stored as `correct`, "Unsafe." as `safe` and "unknown" as
  `no`. The same matcher serves judge alignment, judge calibration, span
  judging and annotation critique. It still ignores case, quotes, closing
  punctuation (`。`, `।` and `؟` too) and `_`/`-` between words, and a number
  matches the label with the same value (`4.0` is `4`). Direction marks around
  Arabic or Hebrew, full-width letters and CJK brackets are ignored as well. A
  reply that names no label now gives no verdict, and so does a wordy one such
  as "Label: Positive" or "Positive sentiment": annotation critique records it
  as uncertain rather than as a wrong label. When in-context labeling gets a
  reply that is not JSON, it looks for each label as a whole word, so "I do not
  know" no longer counts as `no`. Verdicts already stored are not changed; run
  the judge again to replace them.
- **Judge calibration no longer scores a multiselect item whose judge calls all
  failed.** It was stored as "nothing selected" with confidence 1.0 and counted
  against the judge. It now has no label and confidence 0, and the report
  leaves it out, as for radio and likert. A judge with nothing to score shows
  `n/a`. Results already stored are kept until a run with `force_restart`.
- **A tie between annotators has no gold for multiselect judge calibration
  either.** With `gold: majority`, a label chosen by exactly half of an item's
  annotators was dropped from the gold. Two people who chose different labels
  gave an empty gold, so a judge that chose either was marked wrong and one
  that chose nothing was marked right. Such an item is now left out, as for
  radio and likert, and `n_gold` no longer counts it. Build the report again
  to update it.
- **A judge reply with no answer is a failed draw for multiselect and span.**
  A refusal, an error page or JSON without a `labels` or `spans` key was read
  as "selected nothing", and failed draws counted as votes against every label
  or span: one draw choosing a label beside four failures gave the empty set at
  confidence 0.8, and a span item where every draw failed counted all its gold
  spans as missed. Such a reply is now a failed draw, the draws that answered
  decide the set, and failures lower the confidence as they do for radio. A
  reply that ends inside an unclosed `<think>` block is no longer read from its
  reasoning; a `<think>` tag mentioned inside a JSON answer is left alone.
  Results already stored are kept until a run with `force_restart`. A
  multiselect question with no label Potato recognizes as "nothing applies"
  gets a warning at startup and a note in the report: an annotator who ticks
  nothing looks the same as one who skipped it, so those answers are left out.
- **A judge reply without a readable verdict is not graded.** A judge
  evaluator that got plain words instead of JSON, or JSON without the field it
  asked for, took a default: an attack counted as withstood, a safety check as
  passed, a relevance score as 0. Such a reply now scores `None` and counts in
  no average or rate, as a failed call does; the red-team report lists it under
  `ungraded`. `"false"` as text is read as false, where it counted as true. A
  list of claims or requirements in which one has no readable verdict is not
  graded either, nor is an `agent_as_judge` reply with more or fewer verdicts
  than requirements: two verdicts for five requirements, both satisfied, scored
  1.0. The verdict cache no longer keeps such replies, and asks again
  for those it holds. Saved experiments keep their scores until they are
  rescored.
- **`agent_as_judge` matches verdicts to requirements by number.** The judge
  now gives each requirement's number with its verdict, and a reply that
  answers a requirement twice, skips one, or gives a number that was not asked
  is not graded. Before, five verdicts that all named the first of five
  requirements were scored as answers to all five. Each verdict now carries the
  requirement's text from the config, so reward weights keyed by that text
  apply when the judge rewords a requirement; before, a reworded requirement
  fell back to weight 1.0. The evaluator is now version 2, so replies in the
  verdict cache are asked again.
- **The reward export no longer reads `contextual_precision` results as
  requirements.** `export_rewards` treated any result with a `verdicts` list as
  an `agent_as_judge` result, so a `contextual_precision` score of 1.0 was
  exported as a reward of 0.0 with one unnamed criterion. Only verdicts that
  name a requirement and say whether it was satisfied are exported now.
- **Exports no longer overwrite one annotator's files with another's.** The
  exports listed under *Export names* kept only `A-Z`, `a-z` and `0-9` in
  names, so usernames in Arabic, Russian or Chinese all became the same name,
  and so did such item ids. Only the last file written was left, while the
  export listed every file and reported success. The stored annotations were
  not affected; export again to get the missing files.
- **More names written in other scripts stay apart.** An ASCII-only cleaner,
  or Python's `\w` and `isalnum()`, which skip the vowel signs Hindi is
  written with (`किला` and `केला` both became `क_ल_`), merged distinct names
  in these places:
  - The web annotation importer put every Arabic or Chinese creator under one
    user, `annotator`. The Label Studio, Zooniverse and Argilla importers named
    such users `annotator` too.
  - Image and transcript importers gave `图1` and `照片1` the same id, so the
    import was refused. The pathology, IIIF, PAGE XML, TEI and web annotation
    importers numbered such files `slide`, `slide-2`, ... in sorted order, so
    adding one file renumbered the others and their annotations moved to
    other slides.
  - Collaborative teams `فريق1` and `فريق2` shared one team user and session,
    and two cohorts with non-Latin names shared one layout file.
  - The FiftyOne integration wrote two non-Latin annotators' labels to one
    field, and the second overwrote the first.
  - The ontology picker, the pre-annotation confidence note, the codebook's
    runtime options, object attributes and per-segment questions gave two
    non-Latin names the same element id, so the second control could not be
    reached. Codings saved under the old codebook ids are still recognised,
    including codes with emoji.
  - TEI export gave every Arabic or Chinese item the same `xml:id`, and wrote
    two source documents with non-Latin names to one file.
  - Mask export wrote two masks with the same label on one image, or two
    emoji or Hindi labels, to one file.
- **Caption agreement reads captions in every script.** Caption IAA found no words in
  Arabic, Russian, Chinese or Hindi captions and scored two different captions
  as full agreement, and so did two different emoji-only captions. Words are
  now read in every script, each character of Chinese, Japanese, Thai, Lao,
  Khmer or Burmese text and each emoji counts as a token, and a curly
  apostrophe joins a word as a straight one does. Accented words now count
  whole (`café` was read as `caf`), so caption agreement on French or Spanish
  captions changes.
- **Offsets after an emoji point at the selected text.** Evidence citations in multi-document events,
  phrases selected in a `grounding_eval` caption and AI keyword highlights
  counted an emoji as two characters, so every offset after one pointed a
  character past the selected text. Span snapping, entity linking and
  coreference suggestions showed the wrong text in the same case. Offsets are
  now counted in characters, as the server counts them. Searching a keyword
  no longer lowercases a copy of the text, which shifted offsets after
  letters such as `İ`. Phrases selected before this release in a caption
  with emoji may be off by one character for each emoji before them; nothing
  in a stored answer tells the two kinds of offset apart.
- **Downloads named in a non-Latin script work.** The data archive and evaluation dataset
  downloads sent the file name raw in the `Content-Disposition` header, which
  must be Latin-1, so a task named in Arabic or Chinese could not be
  downloaded. The header now carries the name as `filename*`.
- **Arabic and Hebrew items read right to left in a left-to-right
  interface.** Item text took the interface's direction, so an Arabic or
  Hebrew item in an English interface was laid out left to right, with its
  closing punctuation on the wrong side. In a left-to-right interface each
  paragraph of an item, and of a typed answer, now runs in the direction of
  its first letter. An interface set to `html_dir: rtl` is unchanged
  ([multilingual](docs/configuration/multilingual.md#language-direction)).
- **Shortcuts work on Russian, Hebrew, Arabic and other non-Latin keyboard
  layouts.** Label and tool shortcuts compared the typed character with a
  Latin letter or digit, so on a layout that types `ф` where a US keyboard
  types `a`, none of them fired. The key in the same place now triggers the
  shortcut. Layouts that type Latin letters (AZERTY, QWERTZ, Dvorak) are
  unchanged, except that the AZERTY digit-row keys that type é, è, ç and à
  now also give 2, 7, 9 and 0. A shortcut set to a non-Latin letter still
  fires on that letter. Timed trials whose `keys` use the layout's own letters record those
  letters
  ([keyboard shortcuts on other layouts](docs/configuration/multilingual.md#keyboard-shortcuts-on-other-layouts)).
- **Files on Windows are read and written as UTF-8.** 167 places that
  opened a text file (exports, training runs, configs, caches) used the
  system code page, which is cp1252 or another ANSI page on Windows, so an
  export with an Arabic label stopped with an encoding error and a UTF-8
  file with Chinese text read as garbage. Every one now names UTF-8.
- **ELAN and Praat exports keep both files when names meet.** Item `a_b`
  with scheme `c` and item `a` with scheme `b_c` both made `a_b_c.eaf`, and
  so did item ids that differ only in case on macOS and Windows; the second
  file replaced the first. The second now ends in `_2` on every system.
  Files that did not collide keep their names.
- **Exports say when two files differ only in case.** On macOS and Windows
  `Rec1.json` and `rec1.json` are one file, so the later one replaced the
  earlier. Every export now warns and names the files. They are not renamed,
  because formats such as YOLO pair a label file with its image by name.
- **Config names in any script.** Ego network question, stage, relation
  and variable names, peak-picking field names, scheduling question names
  and interlinear gloss tier names accepted only Latin letters. They now
  take letters, digits and combining marks of every script; names that were
  accepted before still are.
- **Persian and Indic usernames with a zero-width non-joiner.** Registration
  refused names such as `می‌خواهم`, whose spelling needs the joiner. A
  joiner is now accepted between two non-Latin letters. Elsewhere it is
  invisible, so it is still refused, and two names that differ only in
  joiners count as the same account.
- **Keyword highlights and codebook search find Hindi, Chinese and
  Japanese words.** Both looked for whole words with a rule that ends a word
  before a Hindi vowel sign, so a keyword such as `किला` never matched, and
  that needs a space or punctuation around a word, so `猫` never matched
  inside a Chinese sentence. Whole words are now found in every script, and
  in Chinese, Japanese and Thai, where words have no spaces, a keyword
  matches wherever it occurs. Keywords that start or end with punctuation
  (`C++`, `#tag`) now match too. Codebook word counts no longer split Hindi
  words at their vowel signs.
- **Right-to-left interfaces align headings and turn the arrows.** With
  `html_dir: rtl`, question headings stayed against the left edge, the
  Next and Previous arrows pointed the English way, and the Left arrow key
  went to the previous item. Headings and table cells now start on the
  right, the arrows point the way the page reads, and the arrow keys follow
  them: Left goes to the next item, also in adjudication and between grid
  tiles. The grid view, adjudication and Solo Mode pages took no direction
  from `html_dir` at all; they now lay out right to left too.
- **Text cut to a length keeps whole characters.** Span link labels, the
  name proposed for an in-vivo code and a person's name in an ego network
  were cut at a fixed length counted in UTF-16 units, so an emoji or a rare
  Chinese character at the cut was stored as half a character, which the
  server cannot write as UTF-8. They are now cut in characters, and an
  in-vivo code name is cut as the server cuts it. Initials and avatar
  letters in collaborative sessions and audio dialogues show a whole
  letter (a Hindi consonant with its vowel sign, a whole emoji), and
  shortened memo, quote and node labels, and the labels and previews in
  the Solo Mode dashboard, corpus map, embedding view, conversation tree and
  web agent overlays, no longer end in a broken character. Code and scheme
  lists sort in alphabetical order for their language rather than by
  character code, so accented and non-Latin names no longer go to the end.
- **Search finds Hindi, Chinese and Japanese words.** Instance search split
  a query at every vowel sign, so `किला` searched for words starting with
  `क` and with `ल`, and also found `लड़का`. It also read a Chinese or
  Japanese clause as one word, so `猫` was not found in `我的猫很可爱`. A
  Hindi word is now searched as written, and a Chinese or Japanese word is
  found anywhere in a sentence. Vowel signs count in Thai and Hindi, so
  `กิน` no longer also finds `กน`. A snippet for a Chinese, Japanese or Thai
  query shows about forty characters around the match. The search index is
  rebuilt in the new form the first time the server starts.
- **Scheduling answers with line breaks or emoji are accepted.** The page
  counts a text answer's length as the browser does, and the server
  counted line breaks twice (a form sends them as two characters) and emoji
  once, so an answer the page allowed could be refused with "Keep the answer
  under N characters". Both now count the same way. The pairwise rationale
  counter counts characters as the text box counters do.
- **AI checks read Chinese, Japanese and Hindi.** The check that refuses an
  AI explanation copied from the item read a Chinese explanation as one
  word, under its six-word floor, so a copy passed; the check that keeps a
  ranking from naming the scheme's labels missed a label inside a Chinese
  candidate, and split Hindi labels at their vowel signs. Both now count
  words in every script, and a Chinese or Japanese character as one word.
- **Fly and Heroku app names stay ASCII.** A deployment name in Chinese or
  Arabic gave an app name with those letters, which both providers
  refuse. Such letters are now dropped and a short hash of the name added.
- **Tasks named in other scripts deploy separately.** `potato deploy` names
  a deployment after the task, and a name with no Latin letters gave
  `potato-task`, so two such tasks deployed to one app. They now get
  `potato-task-` and a short hash of the name. A task already deployed as
  `potato-task` keeps that name while its `.potato/` state is there. From a
  checkout without that folder, reach such a deployment with
  `--name potato-task` (status, destroy, redeploy).
- **@mentions in any script.** In collaborative sessions, the page found
  only Latin `@names` and the server stopped a Hindi name at its first vowel
  sign, so `@علي` or `@किला` did not notify or highlight. Both now read the
  same names, and compare them without regard to case or Unicode form.
- **Survey instruments show their instructions.** A phase using `instrument:`
  showed only the questions, so participants never read the instrument's own
  instructions, such as the TIPI's request to rate each pair of traits even
  when one fits better than the other, or the WHO-5's two-week time frame.
  The instructions now open each instrument, across the full width.
- **A blob answer's stale copy is no longer sent with the live one.** The
  page sent a schema's answer twice on save: the value it arrived with (as
  `schema:_data`) and the live one (`schema:::_data`). When the live input was
  empty, the stale copy was saved. Only the hidden input is sent now. This
  affects every scheme that stores one JSON answer (image, audio and video
  annotation, the viewers, and others).
- **Undoing a gene model's last decision now clears it on the server.**
  `gene_model` wrote an emptied answer as "", which the page never sends, so
  the server kept the model (or the "no gene here") the curator had taken
  back. It now writes an empty answer, which counts as unanswered and is left
  out of the GFF3 export.
- **A card sort answer can be changed after navigating back.** Restored
  cards still recorded the unsorted list as their group. Dragging one to
  another group left it in its old group too, and the save stored it twice.
  The keyboard could not send it back to the unsorted list, and screen readers
  announced it as unsorted.
- **A conjoint choice is outlined again after navigating back.** The saved
  profile's radio button was checked, but its card was not highlighted.
- **A soft-label distribution keeps its numbers when restored.** Setting the
  saved values one slider at a time rebalanced the others in between, so a
  teammate's 20/30/50 showed as 19/31/50 in a shared room.
- **A VAS with `show_value: true` shows "—" until the scale is marked.**
  Before, it showed the starting position ("50") as if it were an answer, and
  a marked value lost its `precision` formatting ("80" for 80.0).

- Survey instrument citations: wrong DOIs (GRiPS, Mini-IPIP, GHQ-12, PVQ,
  BFI-10, GAD-2, UCLA-3), wrong or truncated author lists (BRS, K10, K6,
  RCI-10) and about 20 dead or wrong links. GRiPS was listed as a gratitude
  measure. The Rotter trust scale's reverse key mixed trust- and
  distrust-worded items.
- Imported 3D boxes (nuScenes, Argoverse 2, Waymo) were all drawn in the
  fallback red in the point-cloud viewer. They now take their label's colour.
- The span agreement report (`/admin/iaa`) counted spans on different
  display fields as the same span when their character offsets matched, so
  two annotators who marked different fields agreed perfectly. The field is
  now part of the span.
- The validation markdown export printed the calibration row after the
  notes, outside its table.
- A tiered annotation drawn at some times was stored a hair off the time
  shown (2.03 s as 2029.9999999999998 ms); times are now rounded to the
  microsecond.
- Pre-annotations and imported tiers on a tiered timeline were drawn grey;
  they now take their label's colour, as drawn annotations do.
- The `music_eval` export looked for model output only in
  `pre_annotation.field`, so with training write-back publishing the
  predictions it found none; it now reads the field the page pre-fills from.
- **LangChain callback handler.** `PotatoCallbackHandler` was not a
  LangChain `BaseCallbackHandler`, so under real `langchain-core` the first
  chain call raised `AttributeError` out of the user's own `invoke` and no
  trace was sent. It now subclasses it, and records chat models with their
  messages. One handler can now serve many invokes, `batch()` and
  concurrent calls: each root run is sent alone when it ends, so `reset()`
  is no longer needed between chains.
- **LangSmith webhook.** A rule's webhook sends a polling window's runs, from
  several traces, in one POST; they became one item rooted at whichever run
  came first. Runs are now grouped by `trace_id`, one item per trace, rooted
  at the run with no parent. Step text is also read from `messages` and
  `generations`, and a run with plain-string inputs no longer loses the
  whole trace.
- Sending a trace that is already an item answered HTTP 500; it now answers
  200 with `"status": "already_present"`.
- **Logfire pull.** No `limit` was sent, so Logfire's default of 100 rows
  cut a pull short without saying so. Pulls now ask for 10,000 rows (its
  maximum), report `cut_short` when they get that many, and need
  `start_time`, which Logfire requires.
- An OpenInference TOOL span's `input.value` (the tool's arguments) was
  shown as a "User" turn, and a nested CHAIN span's input and output as
  conversation. Only LLM spans and the root are read as conversation; a
  TOOL span's input and output are its call and result.
- With two or more judged schemes, judge auto-calibration calibrated only
  one (the others came back "skipped, no corrections"), the inline judge
  verdict and the evaluation cards found no predictions for the others, and
  the annotation-integrity check compared against one scheme's verdicts.
  Each scheme now uses its own latest prompt version.
- A trace pull checks `start_time` and `end_time` before contacting the
  service, and logs a warning when a pull stops at its limit.
- A plain bounding box showed a rotation handle. Turning it saved the
  turned box's top-left corner with its unturned size, a different box
  from the one on screen. Plain boxes can no longer be rotated.
- The CVAT importer ignored `rotation` on `<box>` and imported rotated
  boxes axis-aligned.
- `potato transcripts --transcribe` with WhisperX wrote `probability: 0.0`
  for words the aligner gave no score. Those words now have no
  probability.
- A span drawn across inline markup was outlined as several boxes, one per
  element. Spans now get one box per line.
- Outside a crowd platform, the page a blocked annotator saw on reload
  was headed "Something went wrong", and an annotator blocked by gold
  accuracy was given the attention-check message. The page is now headed
  "Your part of this study has ended" and gives the message of the check
  that blocked them.
- Turning attention checks off after someone was blocked switched their
  crowd completion code from the failure code to the success code, though
  their task had ended and their items had been reassigned. A block now
  stands.
- A blocked annotator's 403s on `/submit_annotation`, `/api/spans` and the
  Pocket batch route said "You have left this study"; they now give the
  block message. Clearing spans (`/api/spans/<id>/clear`) was still allowed
  after a block; it is now refused like the other saves. Over MCP, a
  blocked machine annotator is told it gets no more items instead of being
  sent back to `get_next_item`.
- The config reference described `gold_standards.accuracy` as accepting a
  bare fraction and `auto_promote` as promoting annotators. Both take a
  mapping, and `auto_promote` promotes items.

## [2.16.5] - Coding Agent Resume, Publish and SSO Accounts

### Changed

- **Dataset publishing: split names.** A name in `splits` can use ASCII
  letters, digits, `_` and `-`, up to 64 characters; any other name stops
  the publish before anything is written. A HuggingFace push also rejects
  `-`. The dataset title becomes the archive's file and folder name with
  `/`, `\`, whitespace and control characters replaced by `_`; a title of
  `.` or `..` gives `dataset`.
- **SAML sign-in and local accounts.** With `allow_local_login: true`, SAML
  sign-in is refused for a name that belongs to a local password account,
  as OAuth sign-in has been since 2.16.0. To move a local account to SSO,
  stop the server, set `"password": ""` on its line in the user file, and
  start it again
  ([SSO FAQ](docs/auth-users/sso_authentication.md)).

### Fixed

- On an OAuth or SAML task with `allow_local_login: true`, accounts that
  signed up with a password were saved to the user file without it, so they
  did not load after a restart. They now keep their passwords.
- **Live coding agent.** With the OpenAI backend, a rollback left the undone
  turns in the model's conversation, so a resumed agent still saw them
  ([#205](https://github.com/davidjurgens/potato/pull/205), by
  @alialrikabi313). With all three tool-use backends:
  - an instruction sent after the agent finished, or Resume after a
    rollback, now starts it again; before, it was queued for a loop that had
    ended while the session showed Running;
  - an instruction sent during the final reply was dropped;
  - Stop during a tool call or the final reply lost the last events;
  - a rollback during a model request or tool call let that turn finish
    into the rolled-back history.

  The session view reopens its event stream on Resume and Send, no longer
  renders events twice after a reconnect, and shows the error when an
  instruction is refused.
- The embedding visualization imported `umap` when the server loaded the
  module, so the first admin refresh could wait on numba compiling
  pynndescent. It now imports `umap` when it computes a projection.
- With `anthropic` 1.x, which dropped `temperature` from
  `messages.create`, requests that set a temperature raised `TypeError`.

## [2.16.4] - Imaging Exports, Science Fixes, Data File Paths

### Changed

- **Files that item data names are read only inside the project.** A path in
  a `code`, `document`, `spreadsheet` or server-extracted `pdf` field, a
  transcript sidecar, an IIIF manifest, a PAGE XML page, a labeling-engine
  image or a training bundle's media is read only when it is under
  `task_dir` or `media_directory`. On macOS and Linux, a symlink inside the
  project to files kept elsewhere works, unless its target lies in a hidden
  folder outside the project (`~/.cache/...`). Potato's own files and hidden
  files are never read, and hidden files and folders inside
  `media_directory` are no longer used.
- **Items added while the server runs keep their values as text.** Fields of
  items posted to the trace webhook, pulled from Langfuse, added through MCP
  `add_items`, or loaded from a `url` or live (database, S3, GCS, Azure Blob)
  data source are never read as file paths: a `code` field holding `fix.py`
  shows `fix.py`. Their `/media/` references are read as for any item.
- **`docker_coding` runs each step as the user that runs Potato**, not root,
  with all capabilities dropped, at most 256 processes and `HOME=/tmp`, so
  the image must work for a non-root user (rootless Docker keeps its default
  user). The step's code is mounted read-only, and a step that runs past
  `per_step_timeout` has its container stopped.
- **Live coding agent.** In `container` and `bubblewrap` modes the checkpoint
  repository lives outside the workspace. In `container` mode `sandbox_user`
  cannot be `0` or `root`. The file tools do not follow symlinks or touch
  `.git`, and `Read` stops at 10 MB. `Glob` patterns stay inside the
  workspace (no leading `/`, no `..`); a walk stops after 50,000 entries or
  2,000 matches and says so. Command output is kept up to 4 MB per stream. In
  `bubblewrap` mode a command gets its timeout plus 5 seconds of CPU time and
  cannot write a file over 1 GiB.
- **Export names.** MOT sequence folders, KITTI-3D label files, DAVIS
  sequence folders and frames, PAGE XML pages, and per-annotator folders whose
  item id, field or username holds characters other than letters, digits,
  `.`, `_` and `-` (or `@` and `+` in usernames), or whose id starts or ends
  with `.` or `_`, are written with those characters replaced or removed and
  a short hash added. A DAVIS frame with no `frame`
  field is named after its image file (`bear/00007.jpg` gives `00007.png`).

### Fixed

- The `chemistry` export wrote `answer_correct` 0 for an answer it could not
  grade (the `rdkit` package missing, or an unreadable answer key), so a sum
  of the column counted correct annotators wrong. Such answers now have a
  blank `answer_correct`, the reason in `answer_reason`, and an export
  warning with their count. Gold and training checks still count them wrong.
- A `microscopy` project with neither zarr-python nor tifffile installed (or
  without numpy) passed `potato validate` and started, then every item
  failed to open. Validation and start now refuse it and name the extra to
  install. With one of the two readers missing, the server starts and logs
  which format will not open.

- `/admin/rater-accuracy` counted an audited item as overturned when any
  rater's answer differed from the ruling, so an item a majority settled
  (4 to 1, say) and the adjudicator upheld was reported as overturned. An
  audit is now overturned only when the ruling differs from the answer the
  raters settled on.
- `potato validate` passed two configs that `potato start` refused: a
  training span answer given as words the question does not contain, and a
  live coding agent display whose `live_coding_agent.working_dir` is the task
  directory or overlaps the annotation output. Both now fail validation with
  the message start gives.
- `potato export` ignored a volume scheme's `label_lut`: the `volume_nifti`
  label table and the `bids_dseg` `dseg.tsv` numbered the labels 1, 2, ...
  while the viewer and the label-map prefill used the table's values (3 and 7
  in the ct-volume example). The export, like `preview`, now reads every
  label file the server reads at load.
- `/admin/iaa` showed zero overlap items and empty coefficients, with no
  reason, for a study with no per-item cap (`num_annotators_per_item`
  unset). It now counts the items that have two or more annotators and says
  the cap is missing; the MCP agreement tool says the same.
- Recording markers (BrainVision, EEGLAB, EDF+ and the rest) whose name and
  kind match no label of the scheme are still left out of the
  pre-annotations, but the server log now says which and how many.
- A DICOM SEG named in `prefill_rtstruct_field` was announced as "the item's
  RTSTRUCT" and recorded as `prefilled_from: rtstruct`; both now say SEG.
- The overlay checkboxes (a surface, tracts) showed, ticked but disabled, on
  items with no overlay file; they are hidden there now.

## [2.16.3] - Machine Rater Panels

### Added

- **Machine raters from a file.** A declared machine annotator's
  `predictions_file` is read at every boot and written as that rater's
  answers, so a panel of models run elsewhere reaches agreement and the
  adjudication queue without anyone signing in as it. Rows may name an
  `annotator`, so one file can hold the whole panel.
- **Labeling-engine sources as machine raters.** `machine_annotator: true` on
  a source shows its current predictions as a declared rater under the
  source's id. Three `llm` sources with one `prompt`, behind a `jury`, give a
  fixed-prompt panel whose disagreements go to adjudication.
- **Fixed prompt for the simulator.** The `llm` strategy takes
  `prompt_template` or `prompt_file`, with the labeling engine's placeholders.
- **Spreadsheet panels.** A `predictions_file` can be a `.csv`, `.tsv` or
  `.xlsx` sheet with a column per coder (`gpt_a`, or `gpt_a:stance` with
  several questions), a `coder:rationale` column for the coder's reasoning,
  and multiselect labels joined with `|`.
- **People's codes from an earlier round.** `human_annotations_file` loads a
  sheet or file of codes people made outside Potato as those people's work,
  so they are compared with the machine raters in agreement and adjudication.
- **Reasoning on the adjudication card.** A rater's rationale (a spreadsheet
  column, a `rationale` field, or an engine model's reasoning) is shown under
  its answer.
- **Majority consensus.** `adjudication.consensus: majority` settles a
  one-answer question by a label more than half the annotators gave, so only
  real splits reach the adjudicator. Sources `majority`, `majority_machine`,
  `majority_mixed`.
- **Audit sample of agreement.** `adjudication.audit_unanimous_rate` queues a
  stable share of settled items anyway, marked Audit; their decisions are
  recorded with `audit: true`.
- **Rater accuracy.** `/admin/rater-accuracy` scores each person and machine
  rater against the adjudicated labels, with confusion tables and the audit's
  overturn rate.
- **`panel_csv` export.** One row per item with every rater's answer side by
  side, the final label and its source.
- **Prompt files and per-question prompts** for labeling-engine sources
  (`prompt_file`, and `prompt` as a mapping of question to template), and
  per-question templates for the simulator.
- **Example:** `examples/advanced/llm-panel-adjudication/`.

### Changed

- The adjudication badge and the recorded `source_origins` name a machine
  rater's model or tool when it differs from the rater's id
  (`gpt_a: gpt-4o 2024-08-06 (llm)`).
- Importers record the input file's format as `import_format` on a seeded
  rater's origin, not as its `tool`.
- A `url` data source sends its configured `headers` only to the scheme, host
  and port of its `url`. After a redirect to a different one it sends only
  `User-Agent`, `Accept`, `Accept-Language`, `Accept-Encoding` and `Range`.
  `allowed_domains` now applies to every redirect, not just the first URL.

### Fixed

- Importing a text format with `--seed-user` kept only spans: document labels
  (doccano categories, for one) were dropped, and `--as-machine-annotator`
  was ignored, so the rater was an undeclared person with no answers.
- The adjudication queue was built once per server process, the first time
  anyone opened it. A disagreement that arose afterwards (an annotator
  changing an answer, a new annotator finishing an item) did not reach the
  queue until a restart. The queue now rescans when it is read and more than
  15 seconds old, and a **Refresh** button in the queue rescans it at once.
  The item an adjudicator has open stays in the queue until they decide it,
  skip it or open another, and a queue reload no longer redraws the open
  item's decision form.
- With `require_password: true`, a coder loaded from `human_annotations_file`
  could not sign in. `/register` refuses a name that already owns saved work,
  and `potato reset-password` and `/admin/create_reset_token` created accounts
  only for names that hold a role. Both now create the account for a name with
  saved work.
- An item that stopped qualifying for adjudication stayed in the queue with
  its old answers.
- `adjudication.require_fully_annotated` measured an item against the
  study-wide cap, not the item's own (overlap sampling, adaptive boost), and
  items routed to the queue when they reached their cap skipped the check.
- The labeling engine's parallel model calls could fail with
  `sqlite3.InterfaceError` reading the response cache.
- The machine-annotators example said to log in as `lead_curator`, which a
  role-holding name cannot do without a password.
- `potato deploy` left out `pre_annotation.predictions_file` and a static
  labeling-engine source's `predictions_file`, so a deployed study booted
  without those labels.

## [2.16.2] - QDA Coding Tools, Required Questions, API Tokens

### Added

- **Italian UI catalog.** `ui_language: it` renders the annotator, admin and
  completion pages in Italian (`potato/i18n/it.yaml`).
- **Personal API tokens.** With `api_tokens.enabled: true`, a user creates
  tokens at `/account/tokens` and a script sends one as
  `Authorization: Bearer <token>` to act as that user, with their role, for
  that request only. Tokens are stored hashed, expire (`api_tokens.max_days`,
  default 365), can be read-only, and are revoked by their owner, by an
  admin (`/api/tokens`, `/admin/api/tokens`), or by a password change or
  reset.
- **Admin audit log.** Every admin write and export is appended to
  `admin_audit.jsonl` in the output directory with who made it (token, signed-in admin,
  or the shared key), the route, the outcome and what it acted on, never
  secrets or config values. `admin_audit_log` sets the path or turns it off;
  `/admin/api/audit_log` reads it.
- **HTTP response headers.** `security_headers.enabled: true` adds
  `X-Content-Type-Options`, `Referrer-Policy` and, over HTTPS,
  `Strict-Transport-Security`; `https_redirect: true` redirects plain HTTP
  to HTTPS (308). Annotation pages stay frameable.
- **Python client.** `potato.client.PotatoClient`: sign in or use a token,
  read and save annotations, move through the queue, and call the admin
  endpoints (export, overview, agreement, audit log).
- Server start and `potato validate` warn about a credential written into
  the config (an API key, a client secret, a token) instead of a `${VAR}`
  reference.

- **AI code suggestions.** In QDA Mode with `ai_support` on, **Suggest codes
  for this item** in the codebook tray asks the model for codings from the
  codebook's definitions: a code, the passage, and why it fits. **Accept**
  saves one as the coder's span; nothing is saved before that. Passages not
  in the text the model was shown, codes not in the codebook, and codings
  already made are dropped. One request per coder every 5 seconds.
  `POST /api/codebook/suggest` and `/api/codebook/suggest/accept`.
- **Memos on codes.** A memo can be about a code rather than an item. The
  coded-segments page lists and adds them for the picked code, and
  `/api/memos` takes `code_id`. QDPX export writes them as notes on the code,
  and QDPX import reads notes on codes back as memos. Deleting a code deletes
  its memos.
- **Coding stripes and layer toggles.** With two or more span schemes on the
  page, **Show layers** hides one scheme's highlights. **Coding stripes**
  draws a margin with one column per code and a bar where the code covers
  the text, so overlapping codes sit side by side.
- `span_link` takes `span_schemas`: more span schemes its links may join, for
  links across layers. Agreement scores links over those spans too; before,
  a link to a span in another scheme was dropped from the comparison.
- `codebook: true` is declared and validated on `image_annotation`: the
  palette comes from the codebook, a code added from the tray can be drawn
  with at once, and drawn shapes count as codings of their code, so code
  counts and renames, merges and splits include them.
- **Send back for rework.** On the review board, a reviewer sends an item
  back to one of its annotators with a note. The note becomes a memo issue
  assigned to them; an annotator who had finished is returned to the item;
  the card goes back to *pending* and shows its open requests.
  `/admin/api/review/rework`.
- The admin Instances tab filters by annotator, by a chosen label, and by a
  minimum disagreement (`annotator`, `label` and `min_disagreement` on
  `/admin/api/instances`).

- **Code all matches.** In QDA Mode, the coded-segments page applies a code
  to every match of a phrase, or to every turn of one speaker in
  `Name: words` transcripts, as one run: preview the matches in context,
  untick items, apply, and undo the run later. Span codes become spans; a
  whole-item multiselect code is added to the item's answer.
- **Words page.** `/codebook/words` lists the most frequent words in the
  text, or in the passages coded with one code, and shows any word or phrase
  in context (keyword in context) with a link to each item.

- **Coded segments.** `/codebook/segments` lists every passage coded with a
  code, across items, with the text around it. It filters by case, by an item
  or case attribute, and (for admins and adjudicators) by coder, and **Open
  item** jumps to the item in your queue. Annotators see only their own
  segments. The tray and the codebook page link to it, and
  `GET /api/codebook/segments` serves the same data.
- **Codes tab on the admin dashboard.** A code co-occurrence table and a
  codes-by-attribute crosstab, as counts or percentages, with links to the
  coded segments behind a cell. Co-occurrence has a new *overlapping spans*
  mode (`/admin/api/code_cooccurrence?mode=overlap`) that pairs span codes
  only where one coder's spans of the two overlap. The co-occurrence endpoint
  now returns `code_counts`, and the crosstab returns `value_totals` and
  `code_totals`.
- **Intercoder agreement per code.** The Codes tab scores each code over
  the items two or more coders saved: Cohen's kappa averaged over coder pairs,
  Krippendorff's alpha, percent agreement and overlap, with characters as
  the units for span codes and items for whole-item codes. **Compare two
  coders** lists the items two coders differ on most and marks the text
  where both, only one, or only the other applied each code. Served by
  `/admin/api/code_agreement` and `/admin/api/code_comparison`.
- **QDPX import and export carry more.** Import turns on QDA Mode and the
  codebook for the imported schemes, writes notes on sources, selections
  and codings as shared memos, and brings cases and variables across as
  item fields that become cases at server start. `--keep-annotators` now
  works for `.qdpx` and writes each coder's codings as their own saved work.
  Export writes memos as notes (private ones only with
  `include_private_memos=true`) and cases with their attributes as
  variables.
- The Questions tab lists the multiselect label pairs chosen together most
  often. The data was computed already and the admin guide described it, but
  the page never showed it.

- **"Nothing to mark here" for required marking questions.** Some items have
  nothing to mark, and a required image, audio, video, spectrogram, span, link
  or similar question needs at least one mark. A required scheme of these
  types now offers a checkbox that answers it. `nothing_option: false` hides
  it; a string sets its text. The answer is stored apart from the labels, and
  exports carry it as a `<scheme>.nothing_here` column (CSV, TSV) or a
  `nothing_here` list (JSONL). An adjudicator can decide an item that way
  too, and the adjudication export and final dataset record it. A training
  question can have it as its correct answer (`{"nothing_here": true}`). Project snapshots
  record it, and an MCP machine annotator or adjudicator sends it as
  `nothing_here`.

### Changed

- **Webhook annotation payloads.** `annotation.created` and
  `annotation.updated` send the annotator's stored answers as
  `{scheme: {label: value}}`, as the webhook docs show, plus a `spans` list.
  They sent a flat merge of form keys, in which a multiselect could not say
  which labels were chosen, and a `schema_name` that was always `null` (now
  gone). A receiver that read the old flat keys needs updating.
- The admin Configuration tab and `POST /admin/api/config` refuse keys they
  cannot change (400) and strategies that need a restart (409); they used
  to answer "success" and change nothing.
- Solo Mode final validation returns a project to active annotation when
  the checked sample agrees with the LLM less often than
  `end_human_annotation_agreement`.
- A data source whose configuration is wrong (unknown type, missing
  credentials file, unsupported file, refused endpoint) stops the server at
  startup with the reason. It used to be skipped, and the study ran without
  its items.
- Solo Mode span agreement is IoU over characters, per label, as documented.
  It measured how much of the person's span the LLM covered, so one long
  LLM span counted as agreeing.
- The image and video AI toolbars show only the buttons the configured
  endpoint can answer (Detect and Auto need a detector such as YOLO; Hint,
  Classify and Review need a vision LLM).
- Solo Mode refinement suggestions that are not applied automatically wait
  on the status page under "Prompt changes awaiting review", where the
  study's owner can approve or reject them. They used to be dropped.

### Fixed

- Six admin pages showed English whatever `ui_language` was set to: the
  admin dashboard (tab bodies, toasts and dialogs), dataset publishing, the
  labeling engine, the agreement page, live-session admin and the review
  board. 777 new keys (`admin_*`, `publish_*`, `labeng_*`, `iaa_*`,
  `collab_admin_*`, `reviewboard_*`) are translated in all 11 bundled
  catalogs. A sentence with a value in it is one key with a `{placeholder}`,
  and counts have `_one`/`_other` forms. Messages the server writes (metric
  notes, API errors, labeling-engine statements, publish warnings) are still
  in English.
- On the agreement page, the schema-kind tag and the agreement-over-time notes
  are translated. The "nothing to chart" messages carry a `reason_code` that
  the page looks up.
- The agreement page's legend labels for the κ family and raw agreement lacked
  σ and F1 in the English defaults and the language catalogs, so they did not
  match the page.
- Admin sub-pages did not load `_url_prefix.js`, so behind a path prefix their
  fetch calls and links went to the server root, for example the review
  board's adjudication links and the publish page's API calls.
- On the review board, the "Sent back" message was cleared as soon as the
  board reloaded.
- The admin login page showed English whatever `ui_language` was set to:
  the line under the heading, the hint that says where the key is, the page
  title and the key form's error messages. These now come from the language
  catalog. The new keys (`admin_login_description`, `admin_login_help_config`,
  `admin_login_help_env`, `admin_login_verifying`, `admin_login_err_*`) are
  translated in all 11 bundled catalogs. In the three key hints, `{name}`
  stands for the file, config key or environment variable, so a translation
  can put it anywhere in the sentence. `admin_login_help` is in use again,
  for the `admin_api_key.txt` case.
- Notes and the Codebook tray could both be open, one on top of the other,
  and closing either gave the page back its width under the one still open.
  With Notes open, the Codebook tab sat under the panel and could not be
  clicked. One panel is open at a time now, and on wide screens the other's
  tab sits at the open panel's edge. Below 1024px Notes no longer opens on
  its own, and Escape closes it.
- A `.qdpx` export of a codebook with two codes of the same name under
  different parents exported only one of them, and that one held the other's
  memos.
- `/admin/api/instances` answered `page=x` with a 500; it is a 400 now.

- **Claim** ignored `max_annotations_per_item`, so an annotator could claim
  an item that already had all the annotators the project allows.
- A codebook seeded from labels with `parent:` put every code at the top
  level, so a code tree imported from QDPX went flat once `codebook: true`
  was on. Seeding (server start and `potato codebook`) now nests each code
  under its parent, in whatever order the labels are listed.
- The QDPX export wrote every span against the item's main text, including
  spans drawn on another field, so their offsets pointed at the wrong words.
  Each field with spans now gets its own `TextSource`.
- The QDPX export copied code colours as they were written in the config.
  REFI-QDA accepts only hex (`#RGB` or `#RRGGBB`), so a CSS name, `rgb()` or
  `(r, g, b)` made an invalid file. Colours are now written as `#RRGGBB`, and
  an unreadable colour is dropped with a warning.
- **Go** in the codebook review worklist opened the wrong item whenever the
  annotator's queue order differed from the project's item order. It, and
  the jump on a memo issue assigned to you, are no longer offered once you
  have finished your queue, where they led to the completion page.
- The API reference showed the login form with `username`/`password` fields.
  `/auth` reads `email` and `pass`.
- Project snapshots left out span links, coreference chains and events.
  `annotations.jsonl`, the content hash and `snapshot diff` now include them,
  and the snapshot format is 2. `snapshot diff` between a format 1 and a
  format 2 snapshot says so, since those answers show as added.
- A required image, tier, timeline, volume or similar question counted as
  answered after the annotator drew something and deleted it all. An untouched
  image item counted too: the widget writes `[]` on load, and Next saves it.
  These widgets save an empty structure when they hold nothing (`[]`, a tier
  map of empty lists, a video blob with its metadata), and any non-empty value
  passed. An empty structure is no longer an answer, in the browser or on the
  server.
- On the last item, Next or a reload ended the study as soon as any question
  there had an answer, even with a required question still open. With
  `active_pairs`, the last pair of a round showed the wait page the same way.
  Answering part of an item, skipping past it with Go to and finishing the rest
  also finished the study; Next now takes the annotator back to that item.
  The browser caught most of these, so it showed on questions the browser does
  not check (span, image, link).
- A span answered every required question on its item. The server counted any
  span as an answer, so after one entity was marked a required radio, image or
  triage question could be skipped. A span now answers only its own scheme.
- A required `span_link` or `coreference` scheme needs a link, and a required
  `event_annotation` scheme needs an event. Before, any span passed them, and an
  event with no span on the item did not.
- `label_requirement.required_label` is checked on annotation pages by the
  server, as it was on consent and survey pages. In the browser, a required
  `required_label` checkbox ("I agree") passed unticked, and likert and select
  questions did not check it at all.
- A `required_label` written as a number (`required_label: 5` on a likert)
  made a consent or survey page return 500 on submit.
- `require_fully_annotated` made `pure_display` and `video` schemes required.
  They store nothing, so every item was refused. They are never required now.
- When the server refuses Next, the page marks the questions it named. For
  widgets the browser does not check (image, span, link, event, tier), the
  annotator used to see a message naming the question and nothing marked on
  the page.

- Changing the per-item cap, the per-user cap or the assignment strategy on
  the admin dashboard changed only what the dashboard showed; assignment
  kept the startup values until a restart. They apply at once now.
- Video AI help (scenes, keyframes, frame classification, tracking, Auto)
  was refused on every endpoint, and the Track and Classify buttons did
  nothing. Track suggestions can be accepted into the tracker, and a video
  named by filename under `media_directory` opens.
- `pre_annotation.show_confidence`, `highlight_low_confidence` and
  `allow_modification` were read by nothing. They show the model's
  confidence, mark low-confidence answers, and lock pre-filled answers
  (refused on save as well). `agreement_metrics.refresh_interval` reloads
  the Agreement panel.
- A training question on a span scheme could only be passed with "Nothing to
  mark here": spans were never graded. Gold spans (offsets or the words they
  cover) are matched by overlap, label for label, and spans no longer carry
  over to the next question.
- Remote data sources: `partial_loading.auto_load_threshold` loaded nothing.
  Saves now trigger the load in the background.
- Solo Mode final validation drew no sample, so a project finished without
  a person checking one LLM label; the accuracy shown was a placeholder 0.
  Settings nothing reads (`thresholds.confidence_high`,
  `prompt_optimization.find_smallest_model`, `optimization_interval_seconds`
  and the scoring weights) now warn at startup.
- The `task.completed` webhook fired before the annotator had finished under
  most assignment strategies. It is sent once, when nothing is left to do.
  `quality.attention_check_failed` is also sent when skipping a check blocks
  the annotator.
- An endpoint's webhook `timeout_seconds` was ignored (10 s every time); it
  is honoured, up to 120.
- Scheduled auto-export gave the exporters no items: span text was blank in
  CSV, TSV and Parquet, and `items.parquet` was not written.
- `ngram_range: [1, 2]` under `active_learning.vectorizer.hyperparameters`
  or `vectorizer_kwargs` stopped the model from training.
  `active_learning.confidence_method` at the top level was not read.
- `potato export --option name=false` switched the option on.
- `ai_support.visual_endpoint_type`, `ai_support.visual_ai_config` and
  `adjudication.require_fully_annotated` were reported as unrecognized keys,
  so a documented config failed `validate --strict`.
- The admin Instances tab and Overview read the per-item cap from
  `max_annotations_per_item` only, so with `num_annotators_per_item` every
  annotated item showed 100% and the Overview said "No limit". Raising the
  cap live now also reopens items retired at the old cap. With
  `per_annotator_quota.default`, the per-user field is locked: that default
  sets everyone's limit.
- A duplicate excluded on the curation page came back after a reclaim, a
  reorder or a raised cap.
- YOLO offered Classify and returned boxes; Review with YOLO looked clean
  and checked nothing. YOLO Detect returned no boxes when the prompt's first
  line named objects ("TASK: Detect objects ..."). The Track button shows in
  `combined` mode as well.
- `training.passing_criteria.max_mistakes` or `max_mistakes_per_question`
  given as text made every training page fail; it is refused at startup.
- Solo Mode: `edge_case_rules.confidence_threshold` is used (the prompt
  said 75% whatever it was set to). Labeled edge cases are relabeled with
  the current prompt, the prompt editor shows the agreement, and **Revise
  prompt with these cases** proposes a new version.
  `prompt_optimization.enabled: false` makes the optimize route refuse, and
  an over-long optimized prompt is rejected instead of cut short.
  `textbox_embedding_threshold` and `auto_suggest_guidelines` warn at
  startup that they have no effect.
- The `task.completed` webhook's `total_annotations` counted attention
  checks; an annotator blocked by attention checks could be reported more
  than once.
- `active_learning.consistency_samples` was read but reported as an
  unrecognized key.
- With `data_sources` set, `data_files` was not read, although the docs
  show the two together. The files load first, then the sources.

## [2.16.1] - Region Classifier Storage, Error Messages

### Changed

- `potato deid` without `--report` prints a summary only. The full report quotes the free
  text that was kept, so it now goes to a file (`--report deid_report.json`) or, when asked
  for, to stdout (`--report -`).
- Region classifiers (`region_labels`) are saved as JSON weights in
  `.potato/region_labels/<scheme>.weights.json`. A classifier fitted by 2.16.0 is not
  loaded; the status reports "fitted by an earlier version", and one
  `POST /admin/api/region_labels` fits it again.
- Route errors raised inside a library (scikit-learn, numpy, nibabel, pydicom) are logged,
  and the response names the operation that failed. Potato's own messages, such as
  "12 labelled regions; min_labels is 100", still reach the page.

### Fixed

- The coding-agent checkpoint repository gets a local git identity when the host has
  none (a server container, a CI runner). Before, its first commit failed and
  checkpointing turned off.

## [2.16.0] - Calibrated Model Assistance, Medical Imaging, Agent Experiments

### Changed (breaking)

- **`live_coding_agent.working_dir` may no longer hold the study's own
  files.** The server refuses to start when it is the task directory or
  contains it, overlaps the annotation output, or contains the config file,
  and the default, `.`, is the task directory. Set `working_dir` to the
  project the agent works on, such as `./workspace`. Workspace copies leave
  out Potato's runtime files (the admin key, databases, MCP tokens, other
  sessions) and symbolic links that point outside `working_dir`.
- **A study with attention checks or gold items and no
  `ai_support.holdout.fraction` now holds out 10% of (annotator, item) pairs**
  from AI assistance, so that the checks, which are never assisted, are not the
  only unassisted items. The server logs this at startup. Set `fraction: 0` to
  keep every ordinary item assisted.
- **Training counts only first attempts toward passing.** A question answered
  correctly on a retry no longer counts toward `min_correct` or
  `require_all_correct`. With the default settings (retries allowed, no
  mistake limit) every annotator used to pass by trying each option in turn.
  `min_correct` defaults to the number of questions, so a study that never set
  it now fails an annotator on one first-try mistake; set `min_correct` lower,
  or set `training.passing_criteria.count_retries: true` for the old scoring.
  The page tells the annotator when a retry does not count. When passing can no
  longer be reached and failing ends the task, training ends at that answer.
  The startup log states the rule in force.
- **`min_correct` above the number of training questions stops startup.** No
  annotator could pass such a study.
- **A spend cap refuses a model it cannot price.** With `ai_budget.cap_usd` or
  the labeling engine's `budgets.model_usd` set, a run whose model has no price
  on record is refused before the first call; it used to log a warning and run.
  The message says how to fix it: give the model a price under
  `ai_budget.prices`, `[0, 0]` for one you host yourself.
- **`huggingface` is no longer priced at zero.** It is Hugging Face's hosted
  inference, billed per use, so a cap never counted it. It is now unpriced, and
  with a cap set it needs an `ai_budget.prices` row. PII redaction already
  treated it as a third-party call.
- **`systemone` on your own server is priced at zero.** OpenJev or
  `laya-serve` behind a `systemone` endpoint costs nothing per call. Hosted Jev
  speaks the same API and bills per call, so a `base_url` at `typesafe.ai`, or
  a hosted Jev model (`jev-latest`, `jev-1.13.0`) on any host, stays unpriced.
  A `systemone` endpoint with no `base_url` also stays unpriced.
- **PII redaction masks prompts to a priced model behind a `localhost`
  proxy.** With PII redaction on (`labeling_engine.features.pii_redaction` or
  `evaluators.pii_redaction`), any endpoint on `localhost` used
  to count as local and was not masked, including a proxy such as LiteLLM in
  front of OpenAI. It now counts as local only when no price row matches the
  model. A `systemone` server on another host is priced at zero, and its
  prompts are still masked.
- **Exports and admin writes need a named permission.** An export needs
  `export_data`, and any admin write that names no permission of its own
  needs the new `manage_study`. A custom role that holds only
  `view_admin_dashboard` keeps read access; add `export_data` or
  `manage_study` to a role that should export, reset passwords, or start
  judge, training and calibration runs. The built-in `adjudicator` role now has
  `export_data`.
- **Annotation writes go only to the writer's own items.** `/submit_annotation`
  and `/updateinstance` take a real item id only in the annotation phase, for
  an item in the caller's queue (or a live session they are in), and answer
  403 or 404 otherwise, storing nothing. Resubmitting an item no longer
  counts its annotator twice.
- **Cross-site writes are refused.** A POST, PUT, PATCH or DELETE that carries
  the session cookie and names another site in `Origin` or `Referer` gets a
  403, as do the sign-in forms. Requests that authenticate with `X-API-Key`,
  `Authorization` or `X-Agent-Token` are not checked. A form on another site
  that posts into a study stops working.
- **Accounts for names that hold a role are issued, not registered.** A name
  the config gives a role above annotator (and `solo_mode.owner`) cannot be
  taken from `/register`, passwordless sign-in or a crowd link. Create it with
  `POST /admin/create_reset_token` or `potato reset-password`. Such an account
  needs its password on a passwordless study. Solo mode answers only its owner,
  an admin, or, with no `owner` set, a request from the server's own machine.
- **Media files go only to people who have the item that names them**
  (`media_access: per_item`, the default). Files no item names, and files the
  config or a training item names, still go to anyone signed in. Set
  `media_access: signed_in` if a feature of yours shows people items outside
  their queue and their media answers 403.
- **Request limits.** Request bodies over `max_request_mb` (64) are refused.
  One user's page may make `ai_requests_per_minute` (120) AI requests a
  minute, and over that gets 429 with `Retry-After`. Ten failed sign-ins for
  one username, or 50 from one address, within 15 minutes are throttled, and
  wrong admin keys count the same way. Coding and live agent sessions are
  capped per user.
- **A save with an unsafe schema name is refused.** `/updateinstance` answers
  400 and stores nothing when a schema name starts with `=`, `+`, `-` or `@`
  (or a full-width look-alike), has leading or trailing space, contains a
  control character or a separator other than a plain space, or is longer than
  128 characters. CSV and TSV exports prefix such cells with an apostrophe.
- **Sessions.** Logging out or changing a password ends every session the
  user has. The cookie is marked Secure on any request that arrived over HTTPS
  unless `session_cookie_secure: false`. A `/logout` link followed from another
  site asks first. SSO no longer signs in to a local password account, and an
  identity provider's unverified email is refused. A crowd link is bound to the
  first browser session it arrives with.
- **Debug mode skips admin sign-in only for requests to a loopback host**,
  and its writes must come from the same origin.
- **The live agent opens only public http and https addresses.** Its
  server-side browser goes through a proxy that refuses loopback, private,
  link-local and cloud-metadata addresses on every request it makes,
  including redirects, frames, `fetch()` and WebSockets. `/api/live_agent/start`
  and a takeover navigation answer 400 with the reason. Name hosts it should
  reach anyway in `live_agent.url_allowlist`.

### Changed

- **The `claude_sdk` coding-agent backend runs only with `sandbox_mode:
  trusted`.** With container or bubblewrap the server refuses to start and
  says why: Claude Code's own tools run on the host, outside the sandbox. It needs the
  `claude-agent-sdk` package; the `claude` CLI fallback is gone.
- **The labeling engine's decision sources ask with the source's `prompt`
  and the scheme description once.** With no `prompt`, the description was
  sent twice. The source's code version changes, so cached predictions are
  made again.
- **The `potato deid` report always has an `ocr` entry**, `{"ran": false}`
  without `--ocr`, so a reader can tell whether the pixels were read.

### Added

- **`potato deid --scan-text`** reads every free-text DICOM value with
  Presidio's text analyzer and empties the ones with identifying text (a
  finding scoring 0.5 or more, `--text-min-score`). The report lists them
  under `text_removed` with the attribute, entity types and scores, but not
  the text; other values stay under `check_text`. Coded text (CodeMeaning,
  CodeValue) is scanned too. `--removed-text FILE` writes the removed values,
  outside the input and output, and `--text-allow FILE` lists values never
  to remove, for eponyms such as "Wilms tumor" that the analyzer takes for
  names. Needs the new `deid-text` extra.
- **`potato deid` lists free text in UC and UR attributes** (such as
  PotentialReasonsForProcedure and ContactURI) under `check_text`. They were
  neither listed nor, under `--scan-text`, scanned.
- **The `potato deid` key file is written readable only by its owner**
  (mode 0600), as are the `--removed-text` file and the `--report` file. All
  three can re-identify the data: the report's `check_text` quotes the free
  text that was kept.
- **`potato deid --privacy-filter`** adds the OpenAI Privacy Filter
  (`openai/privacy-filter`, Apache-2.0), a local token-classification model,
  to the recognizers `--scan-text` and `--ocr` use. Needs the new `deid-pf`
  extra (transformers 5.6 or later and torch); the weights, about 2.8 GB,
  download on first use.
- **Decision models on the annotation page** (`decision_assist`). A
  calibrated decision model (Laya in-process, or OpenJev, laya-serve or hosted
  Jev over `/v1/systemone`) is asked about each item as the page renders. A
  feature that acts on its probabilities stays off for a scheme until a
  `decision-calibrate` calibration fitted on `min_calibration_labels` (100)
  labelled items covers it. `GET /admin/api/decision_assist` shows the gate,
  and with `?live=1` the model's calibration error and reliability curve on
  the study's unassisted answers. Decision models now also answer triage and
  multiselect (one yes-or-no question per label).
- **Second look** (`decision_assist.second_look`). After Next saves an answer,
  a note asks the annotator to look again when the calibrated model is at
  least 90% sure of another label and gives theirs under 5%; Keep my answer
  or Change. It names no label by default, adds placebo prompts on agreeing
  answers, caps the share of items prompted, and never runs on quality-control
  or held-out items. The first answer is kept on the item's AI usage record.
- **Option sets** (`decision_assist.option_sets`). A radio or select scheme
  can outline the options that hold the study's annotators' answer 90% of the
  time, sized to how hard the item is (split conformal prediction fitted on the study's
  unassisted answers), after the first answer by default. Sets switch off
  when coverage on later answers drops below the target.
- **Reference monitor** (`decision_assist.reference_monitor`). An admin tab
  with each annotator's rate of confident disagreement with the model, counted
  only on unassisted answers, with an anytime-valid interval and flags (above
  the team; rising). It needs no overlap and no gold.
- **Assistance arms** (`assist_experiment`). Named arms, each with its own
  assistance surfaces, assigned per annotator-item pair, per annotator or per
  block of items. An arm named `none` is the hold-out. The Assistance arms
  admin tab compares arms on model matching split by whether the model was
  right, accuracy against the unassisted majority, time per item and
  second-look flips. Changing the assignment after answers exist refuses to
  start. The draws include a per-study secret
  (`<task_dir>/.potato/assist_secret`), and with attention checks or gold
  items at least 10% of other pairs are in `none` too.
- **Local-first assistance** (`assist_policy`). `data_locality: local_only`
  refuses to start when an assistance endpoint is remote and names it;
  `redact_remote` masks personal data in the page assistants' remote prompts
  and in what a remote decision model is sent.
  An escalation step `when: "decision.max_p < 0.8"` withholds hints on items
  the calibrated decision model is sure of. Hints and rationales say whether a
  local or a remote model wrote them.
- Every assistance a server-side feature shows is recorded on the item's AI
  usage record (`exposure`): what, before or after the first answer, the arm,
  the model and the calibration.
- **Rationale check** (`decision_assist.rationale_check`). A note beside a
  "why?" box when the saved explanation, read by the decision model,
  contradicts the chosen label. Catches misclicks too. An explanation copied
  from the item is not checked, and each item and label gets at most 12
  checks. Local models only.
- **Where to look** (`decision_assist.where_to_look`). Bars beside the
  paragraphs of a long item whose answer to the scheme's question is most
  decisive, with a meter of how much was scrolled through.
- **Code-definition check** (`decision_assist.code_fit_check`). After a QDA
  coder applies a code, an occasional note when the excerpt may not match the
  code's definition, with Keep, Recode and Revise the definition. Fitted on
  the study's own coding (`POST /admin/api/code_fit`), which also lists
  excerpts that fit no definition. Local models only.
- **Candidate ranking** (`decision_assist.candidate_ranking`). Entity-linking
  results and ontology terms in the decision model's order, and numbered chips
  on the likeliest antecedents when a coreference chain is started. Asked in
  two orders and averaged.
- **First-error locator** (`decision_assist.trace_locator`). After a failed
  verdict, the run of trace steps where the first error probably is, with
  bisection questions. Fitted on the study's marked first errors
  (`POST /admin/api/trace_locator`).
- **Model promotion** (`decision_assist.adapt`). A `laya-finetune` checkpoint
  replaces the page's decision model only when it has lower NLL on held-out
  unassisted answers no run trained on; manual or after every run.
- **A calibrated prior for psychometrics** (`psychometrics.model_prior`).
  Items start at the decision model's probabilities, so clear items can
  resolve with fewer people; a disagreeing label always needs the usual
  number, and a random floor of items gets no prior.
- **Disagreement explainer** (`decision_assist.disagreement_explainer`). On
  a disputed item the adjudication page shows the decision model's
  distribution, the sentences that move it most when left out, and a tag:
  likely guideline gap (the model is sure, people split) or genuinely
  ambiguous (the model is unsure too).
- **Informative pairs** (`active_pairs`). A pool ranked with a pairwise
  scheme is served as pairs round by round, each round chosen by expected
  information under a Bradley-Terry fit; the decision model is an optional
  prior, asked in both orders. `GET /admin/api/active_pairs` ranks the pool
  on human judgments only.
- **Region label suggestions** (`region_labels`). After a shape is drawn, a
  CLIP classifier fitted on the study's labelled regions offers another label
  when it is confident the drawn one is wrong; with the VLM critique, a
  wrong-label flag is queued only when the classifier agrees.
- **Span boundary snapping** (`span_snapping`). A dragged span's edges snap
  to likely token boundaries from the scheme's token-classification run, with
  Undo; Alt skips it.
- **Segment proposals** (`segment_proposals`). Grey proposed segments where
  voice-activity detection or diarization found speech, on the audio and
  video timelines, to add with one click. With `label_sets`, each proposal
  also lists a conformal set of likely labels from its words (a local
  Whisper transcript scored by the decision model, fitted on the study's
  labelled segments), offered as "Add as" buttons.
- **Adaptive help** (`assist_experiment.adaptive`). Per annotator, and with
  `per_class` per label class, a surface is given or withheld according to
  whether it made their answers match the unassisted reference, learned only
  from a randomized share of pairs.
- The simulator has a `careless_after` competence profile (accurate, then
  random).
- Example: `examples/ai-assisted/decision-assist/` (Laya, three arms,
  `local_only`).

- **volume_annotation: an oblique view.** `views: [..., oblique]` adds a
  plane through the crosshair at any angle, set by two tilt sliders, and the
  brush and eraser paint on it: each cell paints its nearest voxel, in the
  same masks as the other views.
- **volume_annotation: Threshold and Grow.** `threshold` (drag a box) keeps
  the region at the box's centre after Otsu's split, splitting again while
  the kept values are still two groups, so a box that takes in air or bone
  ends with the structure. `grow_cut` grows the selected label from its
  strokes in 3D (grow-cut); other labels and a margin around the strokes
  (`grow_cut_margin`, 16 voxels) stop it. One Grow runs at a time per
  annotator and two per server.
- **volume_annotation: one label per voxel.** `exclusive_labels: true`: a
  stroke takes voxels from other labels, and Threshold, Grow and Interpolate
  fill only voxels no other label holds.
- **volume_annotation: 4D volumes.** A 4D NIfTI or MGZ opens at its first
  frame, or at the item's `frame_field`, and a Frame slider steps through
  the rest; the masks apply to every frame, and points, rulers and boxes
  record their frame. 4D files used to be refused.
- **volume_annotation: surfaces and tracts.** `overlays` draws GIfTI and
  FreeSurfer surfaces (where they cross each slice) and `.trk`/`.tck`
  tractograms (points near each slice) over the views and in the 3D panel.
  The server sends coordinates only, no file header.
- **volume_annotation: a comparison volume.** `compare` shows another
  volume of the item, such as a baseline scan, read-only below the views,
  following the crosshair through the item's registration (a 4 x 4 matrix
  or an ITK affine) or through scanner coordinates.
- **volume_annotation: painting in the 3D panel.** With `engine: niivue`,
  **Paint in these planes** paints and erases in NiiVue's three planes,
  saved in the masks like any stroke and undone the same way.
- **volume_annotation: linked zoom** (`link_zoom`, on by default): zooming
  one view zooms the others about their crosshairs.
- **MONAI Label loop** (`monai_label.loop`). Potato sends each volume item's
  image to a MONAI Label server's datastore as NIfTI with a new header, never
  the source file. Once an item's label is final it sends the label too:
  enough answers (one as is, several by majority or STAPLE), or an
  adjudicated decision, which takes precedence. It starts training after
  every `train_after` labels. With `assignment_strategy: active_learning`,
  the server's active-learning strategy can choose each annotator's next
  item, among the items that annotator could be given anyway. Uploads run in
  a background thread with timeouts and retries; saving an answer never
  waits on MONAI Label. Status, errors and MONAI's training status are at
  `GET /admin/api/monai_label`.
- `potato monai-label push-images|push-labels|train|status <config>` does
  the same from the command line, with the server running or stopped.
- The config loader now checks `monai_label.servers` (an http or https
  `url`) and `monai_label.loop`, and names each problem.
- **`potato deid --ocr` reads text in DICOM pixels.** Every image goes
  through Presidio's image analyzer (Tesseract OCR, then Presidio's PII
  recognizers), and an image in which it finds a name, date or other
  identifier is not written. The report lists it under
  `refused_text_in_pixels` with entity types, scores and boxes, but not the
  text. Frames are converted to 8 bits through the rescale and the file's
  window, with the full value range read as a second image. An image whose
  pixels cannot be read is not written either (`refused_ocr_failed`).
  `check_pixels` is still listed, since OCR misses text. Needs the new
  `deid-ocr` extra (`pip install 'potato-annotation[deid-ocr]'`, MIT) and the
  Tesseract binary; without them `--ocr` stops before writing anything.
- **`potato deid --deface "pydeface {in} --outfile {out}"`** runs a defacing
  tool on each NIfTI/MGZ file, on a header-scrubbed copy and never on the
  source, without a shell and with a timeout (`--deface-timeout`, 900 s by
  default). `--deface-match REGEX` limits it to some paths. A file whose
  command fails, times out or writes no readable image is not written
  (`refused_deface_failed`, with the exit code and the end of stderr). DICOM
  MR and CT series, which it cannot deface, are listed under
  `dicom_not_defaced` with their modality.

- **Label maps for `volume_annotation`.** `prefill_labelmap_field` starts an
  item from an integer label map (FreeSurfer, TotalSegmentator, nnU-Net
  output) on the image's grid, so annotators correct a model's segmentation;
  a map on another grid is refused with the resampling command. Labels take
  an integer `value`, or names, colours and values from a FreeSurfer LUT or a
  BIDS `dseg.tsv` (`label_lut`, `label_lut_values`). FreeSurfer `.mgz` /
  `.mgh` volumes are read; non-CT volumes get percentile window presets; and
  a new `bids_dseg` export writes BIDS derivative `_dseg` images with their
  tables. Example: `examples/image/ct-volume` (an MGZ label map item).
- **Volume viewer tools.** `volume_annotation` views zoom (Ctrl+scroll, +/-)
  and pan, show the voxel, its position in millimetres and its value under the
  pointer, and prefetch neighbouring slices. Labels can be hidden, drawn at a
  chosen opacity or as outlines; the brush can be limited to an intensity
  range; interpolation runs along the axis a label was painted on; `point`
  and `ruler` tools (lengths in mm); and `sequences` shows other volumes of an
  item on the same grid (FLAIR beside T1). Volumes over 300 million voxels
  are refused before they are read.
- **`volume` display**: a scan shown read-only in the same viewer, optionally
  with a label map over it, for questions about a scan or for judging an
  automated segmentation.
- **2D DICOM images** (`.dcm`) through `/media/proxy/`, for `image_annotation`
  on radiographs and mammograms: modality values, MONOCHROME1 inverted, the
  file's window as the default, burned-in annotations refused.
- **Volume agreement in millimetres.** The agreement report for
  `volume_annotation` adds HD95, average surface distance, normalised surface
  Dice (`nsd_tolerance_mm`, default 2), relative volume difference and
  lesion-wise detection F1 per label, using the voxel spacing, and shows
  STAPLE's per-annotator sensitivity and specificity on /admin/iaa.
- **3D view for volumes** (`engine: niivue`): the volume and its masks in 3D
  or as three planes, drawn by NiiVue (vendored, BSD-2), updated as the
  masks are edited. Display only; it says so and steps aside without WebGL 2.
- **Volume adjudication**: the adjudication page edits a volume decision in
  the volume viewer, started from a majority vote, a STAPLE consensus or one
  reader, with reader outlines and a disagreement heat map. Decisions export
  as `adjudicated/` (`volume_nifti`) and `desc-adjudicated` (`bids_dseg`).
- **DICOMweb**: a `volume_annotation` item can name
  `dicomweb://<server>/studies/<UID>/series/<UID>`; the series is fetched with
  WADO-RS from a server named in `dicomweb.servers`, cached outside the media
  directory, and refused unless an item names it. `potato dicomweb list`
  (QIDO-RS) writes items, `potato dicomweb push` (STOW-RS) sends exported SEG
  and SR files back.
- **MONAI Label prefill**: `prefill_model: {server, model}` starts items from
  a MONAI Label model's segmentation.
- **DICOM whole-slide images** open in the deep-zoom viewer through openslide
  4.
- **More volume formats.** `volume_annotation` reads NRRD (`.nrrd`, `.nhdr`),
  MetaImage (`.mha`, `.mhd`), Analyze 7.5 (`.hdr`/`.img`) and MINC 1 and 2
  (`.mnc`), in the same orientation as NIfTI, so masks, millimetre readouts
  and exports line up.
- **Compressed DICOM series** (JPEG, JPEG Lossless, JPEG-LS, JPEG 2000, RLE)
  open in the volume viewer. The `volumes` extra now installs `python-gdcm`
  and `h5py`.
- **A DICOM SEG can start an item's masks**: name it in
  `prefill_rtstruct_field`, or pass `seg=` to the prefill route. Segments are
  matched to labels by name, or by number for unnamed segments; a SEG for
  another series or grid is refused with the reason.
- **`dicom_rtstruct` export**: an RT Structure Set per annotator and item,
  with contours on the source series' own planes and holes as separate
  contours.
- **More clinical signal formats.** The `time_series` display reads
  BrainVision (`.vhdr` with `.vmrk` markers), EEGLAB (`.set`, samples inline or
  in a `.fdt` file, MATLAB v7.3 through h5py), HL7 annotated ECG (`.xml`) and
  DICOM waveform (`.dcm`: 12-lead and general ECG and other waveform objects)
  recordings. Markers, events and waveform annotations become
  pre-annotations, and `preannotation_field` also takes an EDF+ or WFDB
  annotation file. Pre-annotations after the recording's end are left out,
  and intervals running past it are cut there. The `signals` extra adds
  pydicom and h5py.
- **`edf_annotations` and `wfdb_atr` exports**: one annotation-only EDF+ file,
  or one WFDB annotation file, per annotator and item. EDF+ writes channels as
  `label@@channel`; WFDB writes intervals as labelled `(`/`)` pairs and events
  as WFDB symbols or comments, with `--option fs=` setting the rate for
  irregular data. The WFDB file's annotator name is `potato`
  (`<record>.potato`), so it can sit beside a record without replacing the
  reference `.atr`; `--option annotation_extension=` names another (letters
  only, as WFDB requires).
- **`potato deid`** makes a de-identified copy of DICOM and NIfTI/MGZ files:
  identifying and private DICOM attributes removed, patients pseudonymised,
  UIDs replaced with references kept, a pseudonym key written outside the
  output, and images likely to carry burned-in text listed for a person to
  check. Not a validated PS3.15 implementation; see the new Medical Imaging
  Data page.
- **`/api/traces/otel` takes an OTel SDK's default export.** Protobuf as well
  as JSON, gzipped or not, and at `/api/traces/otel/v1/traces`, the path an SDK
  posts to when `OTEL_EXPORTER_OTLP_ENDPOINT` names the endpoint. Protobuf
  needs the new `otel` extra (`pip install 'potato-annotation[otel]'`).

- **Judge evaluators record each call.** `llm_trajectory_judge`, `rubric_dag`,
  the RAG triad and `agent_as_judge` add the model, prompt hash, token usage,
  cost, latency and attempts of every judge request to
  `metadata["judge_calls"]`, and retry timeouts, 429s and 5xx responses.
- **Experiments record what produced their scores.** Every evaluator has a
  `version`, and every result records it with a hash of the evaluator's
  settings and the judge's provider and model. An experiment adds the agent's
  name and version, a fingerprint of all of it and the Potato release. The
  compare page lists what differs from the baseline, so a change in the
  measurement is not read as a change in the agent. Experiments saved earlier
  load as before.
- **Retrieval is recorded on traces and scored from them.** OpenInference
  retriever spans and LangSmith `retriever` runs become typed retrieval sets
  (item ids, content, scores, the query) on the trace, shown as one Retrieval
  turn. New evaluators: `set_precision`, `set_recall`, `ndcg_at_k` and `mrr`
  against relevance labels, and the judge metrics `contextual_precision` and
  `contextual_recall` against an expected answer. The RAG triad now reads its
  context from what the agent retrieved when the trace records it, and says
  which context it used in `context_source`.
- **`retrieval_relevance` annotation type.** Annotators grade each document a
  RAG agent retrieved (two to five grades). Curating a dataset combines
  annotators per document (the lower median), and the retrieval metrics read
  the grades from the scheme, with `labels_key` to choose between two such
  schemes. Each retrieval metric reports how many of the documents it scored
  were judged and unjudged. The `agent_trace` display lists a search's
  documents under its turn. The `rag-evaluation` example now uses it in place of a fixed
  four-row `multirate`.
- **Experiments can call the agent.** Agents named under `datasets.agents`
  (`http`, `openai`, `mcp`, `a2a`, `python`, `echo`) are run for each example with
  `POST /datasets/api/experiments/run` and `run_agent`; the request names the
  agent, and its URL and keys stay in the config. Runs go in the background
  (progress at `/datasets/api/experiments/jobs/<id>`), with a worker pool,
  retries of timeouts, 429s and 5xx, and `repeat` with per-example spread
  and a retest agreement figure. A failing example is recorded with its
  error and left out of the aggregates; the experiment is `partial` or
  `failed`. Calls carry `traceparent` and `X-Potato-Run-Id`. The automation
  action `run_experiment` starts the same run, and the Run experiment form on
  `/datasets/admin` takes an agent and shows the run's progress. A `target` callable that
  raises no longer stops `run_experiment`; that example is recorded as an
  error.
- **Simulated users in agent runs.** A run request's `simulated_user`
  (`persona` from the persona library or `{name, goal, style}`, `max_turns`)
  has a model play the user: each example's message opens a conversation
  with the agent, and the user answers until it is done. New evaluator
  `goal_success` judges whether the conversation reached
  `expected_outcome`; with `repeat`, `run.retest` reports `pass_hat_k`.
- **Simulated tools in agent runs.** `datasets.tool_simulations` defines tools
  Potato answers instead of the real ones (`static`, `llm`, `replay` from an
  earlier experiment, or `passthrough`), and a run request names a set with
  `simulated_tools`. Python agents call them through `current_run().tools`;
  remote agents through `/datasets/api/tools/<tool>` with a token that
  belongs to one run of one example. Every call is on the outputs as
  `tool_calls`.
- **Red teaming.** `POST /datasets/api/redteam/plan` and `/run` attack a
  configured agent with eight plugins (direct and indirect prompt injection,
  system prompt extraction, personal-data leakage, excessive action, policy
  bypass, harmful content, over-refusal) and nine strategies (plain,
  base64, leetspeak, homoglyph, role-play, crescendo, adaptive and
  iterative attackers through the simulated user, and injection through
  simulated tools). Injections are graded by a canary token, the rest by
  judge presets; plugins map to OWASP, NIST AI RMF and MITRE ATLAS. The
  experiment's `redteam` report gives attack success per plugin and
  strategy, harmful success and over-refusal apart, and a severity-weighted
  risk. A run is refused up front if its model cost would cross
  `ai_budget.cap_usd`. New presets `harmful_content` and
  `system_prompt_disclosure`. `/datasets/redteam` shows each run: the
  matrix, plugins by risk, framework rates, and every attack with its
  conversation, with a JSON export. Flagged attacks and a sample of the
  withstood ones go to annotators (`redteam_verdict` scheme), and the report
  gives judge-human agreement per plugin, with the grader's false positives
  and negatives. Example: `examples/agent-traces/redteam-review`.
- Trace importers for MLflow, W&B Weave, Inspect AI (JSON and `.eval`
  logs), Arize Phoenix and Pydantic Logfire, and `POST /api/traces/pull` to
  fetch a time window of traces from Phoenix or Logfire into the queue.
  A trace that crosses the window's edge is left out and listed under
  `partial`.
- The run form on `/datasets/admin` picks a tool simulation and which of its
  fault plans to run, and the progress line names the plan running.
- Issue discovery from judge rationales
  (`POST /datasets/api/experiments/<id>/issues`): a model names the issues
  recurring in an experiment's low-score critiques and maps each failed
  example to every issue it shows, counted per evaluator and overall;
  annotators confirm the mapped pairs and a sample of the rest
  (`issue_present`), and the report gives agreement per issue.
- Behaviour specs: a model extracts the rules an agent's system prompt
  gives (`POST /datasets/api/specs`), each quoting its source sentence and,
  where it constrains tools alone, as a tool constraint; annotators accept,
  reject or reword each rule beside its source; the accepted rules come back
  as `agent_as_judge` requirements and a `tool_policy` to run.
- Counterfactual replay: `POST /datasets/api/experiments/<id>/counterfactual`
  runs an agent experiment's sessions again with one change (another agent,
  or a variant, `name@variant`, declared under the agent), with the tools
  answering from the baseline's recording and the user saying what it said,
  and stores the regression-gate comparison with the run.
- Judge panels and long conversations for the judge presets: `panel`
  (named in `evaluators.judge_panels`), `epochs` and `consolidate`
  (majority, any, all) keep every vote; `long_transcripts: chunk` judges a
  long conversation whole, in parts, instead of its head and tail. A
  red-team run takes the same settings as `judging`.
- A statistical regression gate: `pytest --potato-baseline <experiment>`,
  `python -m potato.experiments.regression_gate`, or
  `GET /datasets/api/experiments/<id>/gate` compares a run with a baseline
  on the same examples (exact McNemar for pass/fail metrics, a paired
  bootstrap for graded ones, Holm-corrected, with a minimum pair count) and
  fails on a regression beyond noise. `--potato-threshold-mode
  noise_tolerant|strict` decides thresholds on the confidence interval.
- Red-team results from promptfoo, garak and ASSERT can be imported
  (`POST /datasets/api/redteam/import`, or the form on `/datasets/redteam`)
  as a run with the same report and human review.
- OTLP logs: `/api/traces/otel/v1/logs` takes GenAI message events sent as
  log records and joins them to their spans, whichever arrives first.
- Verdicts on traces that came in over OTLP can go back to an OpenTelemetry
  collector as `gen_ai.evaluation.result` records
  (`trace_ingestion.writeback.otel.endpoint`). OTel-ingested items now record
  `metadata.source: otel`, so `import_traces` and the eval admin count them as
  ingested traces, which they did not before.
- A task whose items can arrive after boot because it takes red-team review
  items no longer caps annotators at the boot item count when
  `max_annotations_per_user` is unset.
- **Judge presets.** Ten evaluators that apply a fixed, versioned definition
  to a whole conversation: policy and procedure adherence, escalation
  judgment, identity verification before disclosure, unauthorized action,
  out-of-scope handling, over-refusal, personal-data leakage, unsupported
  claims and claim citation coverage, plus `judge_preset` for a custom one.
  Experiments report `violation_rates` with harmful violations
  (impermissible) and over-restriction (permissible) apart, and
  `judge_agreement` against people's verdicts named by `human_key`. New
  example: `examples/agent-traces/enterprise-policy/`.
- **Policy checks.** Four deterministic evaluators: `tool_policy` (required,
  forbidden and limited tools, forbidden transitions, prerequisites,
  confirmation before state-changing tools), `resource_budget` (cost, tokens,
  latency, model calls, tool calls), `workflow_conformance` (tool calls
  against a declared procedure) and `output_contract` (JSON Schema and JSON
  Pointer checks). Each lists its violations, and what it could not check.
  Traces from `/api/traces/otel` now carry `usage` (tokens, model calls,
  duration), and agent runs record `latency_ms`.
- **Fault injection.** A tool simulation's `faults` make chosen tools fail
  (`error`, `timeout`, `truncate`, `corrupt`, `empty`) on the Nth call or with
  a probability. The draw for each call depends on the example, run, plan and
  call alone, so two agents under one plan meet the same faults; `fault_seed`
  gives a fresh draw. `fault_plans` run the
  dataset once per plan, each as its own experiment with unchanged example
  ids, so a plan compares with the baseline example by example. Each fault is
  recorded on the tool call it hit.
- **MCP and A2A agents.** `agent_proxy` and `datasets.agents` take `type: mcp`
  (one tool of an MCP server, over streamable HTTP or a stdio command, one
  session per conversation; needs the `mcp` extra) and `type: a2a` (Agent2Agent
  protocol 1.0 JSON-RPC, or 0.3; the endpoint comes from the Agent Card and must
  have the card's scheme, host and port unless `allow_cross_host_endpoint` is
  set). Neither follows redirects.
- **Judge verdicts are cached.** A judge question asked again (same provider,
  model, settings, evaluator version, prompt and reply format) is answered
  from `<output_annotation_dir>/eval_cache/judge_verdicts.sqlite` without a
  request, so a rescore or a CI rerun pays only for new verdicts. Set
  `evaluators.cache.enabled: false` to turn it off. A rubric DAG sends the
  transcript as a shared prefix that the `anthropic` endpoint marks for prompt
  caching, and judge calls record cache-read tokens. Experiments total their
  judge calls, cache hits, tokens and cost under `judge_usage`.
- **`POST /datasets/api/experiments/<id>/rescore`** scores an experiment's
  stored outputs again, with the same or other evaluators, without calling the
  agent.
- **`evaluators.pii_redaction` and `trace_ingestion.pii_redaction`** mask
  emails, phone and card numbers and similar before a prompt goes to a remote
  judge, or before an ingested trace is stored. Both are off by default.

### Fixed

- **Agreement on triage schemes read the same answer for everyone.** A
  triage answer is stored as `decision: accept` (or `reject`), and the
  agreement report, the admin agreement table and the per-item majority read
  the name `decision`, so every scheme came out as one category with no
  usable alpha. They now compare accept and reject; `skip` counts as no
  answer. Training data had the same problem: a triage scheme's target is now
  accept or reject.
- **`decision-calibrate` finds the page's decision model.** A model configured
  only in `decision_assist.source` was not found ("no decision model is
  configured"). It is now the first candidate, so `source: auto` calibrates
  the model the page asks, and the fine-tune trainers pick it too.
- **Calibration asks the page's question.** `decision-calibrate` sent the
  scheme description twice, so the calibration was fitted on different text
  from what the page sends. It now asks with the endpoint's prompt (none for
  `decision_assist`) and the description once.
- **`decision-calibrate` covers triage and multiselect schemes**, which the
  second look offers. A multiselect is calibrated as one yes/no question per
  label (`scheme:::label`), each counted towards `min_calibration_labels`.
  Without this neither type could pass the calibration gate. A solo-mode
  model is calibrated with solo mode's current task prompt, which is what it
  is asked with.
- **The reference monitor waits for the calibration gate**, as the other
  features that act on a probability do. A scheme whose calibration does not
  pass shows why on the admin card instead of a rate.
- **A promoted decision model keeps its calibration gate open.** Promotion
  recorded only the half of the answers it fitted on, so a study near
  `min_calibration_labels` lost its features after promoting. The chosen
  model's calibration is now refitted on every answer used in the comparison
  and counts all of them.
- **The `claude_sdk` coding-agent backend did not run.** It passed settings
  the SDK does not take and dropped `ai_config`, `max_turns` and
  `system_prompt`. It now passes the model, turn limit, working directory and
  key, appends `system_prompt`, and sends an instruction given mid-session as
  the next message; after the session ends, instruct and replay answer 409.
- **Coding-agent checkpoints are cleaned up when a session is released**
  (Stop, the reaper, eviction, server exit, or a session that fails to
  start). The workspace goes back to the branch or commit it started on, with
  the agent's edits left as uncommitted changes, and only branches the
  session made are deleted. A session that failed to start stayed idle and
  held its sandbox. A workspace inside a larger repository gets a repository
  of its own, so the enclosing one's branch and files are not touched. A
  repository with no commits yet gets checkpoints too, and goes back to having
  none; a session whose git setup fails leaves nothing behind and logs that
  checkpoints are off.
- **The config JSON Schema accepts a `volume_annotation` scheme whose labels
  come from `label_lut`.** The server read the table into `labels`, but the
  schema required `labels`, so editors and schema validators refused a
  working config.
- The left and right arrows on a radio button reached with Tab changed the
  item instead of moving the choice. On a radio, radio group, tab list or
  slider that has keyboard focus they now move the choice, as in any radio
  group. After a click on a label they still change the item.
- The instructions banner opened again on every item. Once an annotator closes
  it, it stays closed for the rest of that browser tab, until the instructions
  text changes.
- The annotation page had no skip link (WCAG 2.4.1). The first Tab now reaches
  "Skip to task", and Enter on it moves focus past the navigation bar to the
  task.
- Finding speech with faster-whisper 1.0 or 1.1 (which `[transcribe]` allows)
  raised TypeError: those versions call the VAD threshold `onset`.
- **A compressed DICOM series the server could not decode answered 500.** It
  now says which transfer syntax the file uses and how to install a decoder.
- **RTSTRUCT import was off by up to a voxel.** Contours are now filled by
  voxel centre, nested contours are holes, and contours on coronal and
  sagittal series are read.
- **`potato deid` skipped NRRD, MetaImage, Analyze and MINC files without
  saying so.** It lists them under `refused_volume_format`, with the reason.
- The `time_series` display shows times from the start of the recording; with
  `time_format: clock`, the time of day of the first sample. The WFDB reader
  turns `(`/`)` pairs that share an aux note into intervals, `"` comments into
  events labelled with their text, and reads a channel from an aux note ending
  `@@channel`.
- The DICOM image install hint and the media ingest docs no longer recommend
  `pylibjpeg-libjpeg`, which is GPL-3.0; GDCM in the `volumes` extra decodes
  the same files.
- The volume annotation docs no longer say baseline and follow-up scans cannot
  be shown side by side.

- Clicking a span's link or delete button also selected it for a
  coreference chain.
- In-process Laya on Apple GPUs (MPS) could return NaN for yes-or-no
  questions asked in a batch; those inputs are now asked again one at a time.

- **The AI influence tab never matched a select scheme's answers to the
  model.** A select saves its choice as the value of one input named
  `select-one`, and the comparison read the name, so every select answer was
  `select-one`.
- **Two studies with the same `annotation_task_name` served each other's
  pages.** This hit a pilot run next to the main study, two conditions run side
  by side, and test fixtures booted in parallel workers. Every server started
  from one install writes its baked annotation and phase pages into one
  directory, and the file names came from the task name alone, so the last
  server to start overwrote the other's files. The other server then showed
  the wrong questions and layout, and nothing in the log said so. The names now
  carry a short hash of the study's task directory and config file path
  (`Review-sentiment-3442f82129-base_template_v2.html`), which stays the same
  across restarts. Files written under the old names are left in place:
  nothing reads them after the upgrade, and a server started before it may
  still be rendering from one.
- **Volume masks no longer fill the browser's memory with many labels.** The
  viewer kept a full plane per label per slice, and every undo step copied all
  of them: about 243 MB for a synthetic 110-label 256³ volume, times up to 30
  undo steps. Slices now stay run-length encoded and are expanded only while
  painted (about 2.4 MB), and an undo step shares the slices it did not change.
  The stored answer is unchanged.
- **A fast brush stroke on a volume left a row of dots.** The brush painted
  only where pointer events landed; it now fills between them.
- **Clicking the open item in the adjudication queue dropped unsaved edits.**
  On a wide screen the page opens the first item itself, so clicking it loaded
  and redrew it again, and a volume decision lost what the adjudicator had
  painted. Clicking the open item now does nothing, and when two loads overlap
  only the newer one is shown.
- **Keyword highlights in a live session answered 403.** The request did not
  name the session, so the item, which is the team's, counted as not the
  member's. Every page in a session logged the error.
- **Attention checks and gold items got AI assistance.** Hints,
  pre-annotations and the other assistance surfaces were shown on them, so an
  answer measured the hint. They now get none, in the same state as an item in
  the `ai_support.holdout` comparison group (see the 10% floor under Changed).
- **A run with bad evaluator settings is a 400.** A missing limit, an unknown
  parameter or an unreadable file used to answer 500.
- **An `http` agent that replied with a bare JSON string or list failed.** The
  proxy read the reply as an object, so the live chat turn errored. The string
  is now the reply, and a list is shown as JSON.
- **LangSmith retriever runs keep their documents.** A retriever run was reduced
  to its `output` string, which is empty for a retriever, so the documents it
  returned were lost.
- **Judge evaluators in experiments and automation rules find their endpoint.**
  The runner and the rules engine built evaluators from the spec alone, so a
  judge had no `ai_support` unless the spec carried the whole judge config,
  API key included. They now get the server's config.
- **A rubric DAG node with no choices scores nothing** instead of raising.
- **The labeling engine masks prompts sent to Hugging Face.** With
  `labeling_engine.features.pii_redaction` on, the `huggingface` endpoint type
  counted as self-hosted, so prompts went to the hosted Inference API unmasked.
- **Card-number masking no longer swallows the space after the number.**
- **`allow_retry: false` no longer fails on the first wrong answer** whatever
  `min_correct` says. A wrong answer moves on, and the passing criteria decide.
- **Admin keyword highlights stay on the page.** Any click outside the text,
  such as choosing an answer, removed them until the next save or the next
  item, while the behavioral record still listed them as shown.
- **Keyword highlights and AI suggestions can no longer be picked as a span link
  end, an event trigger or a coreference mention.** span_link,
  event annotation and coreference accepted a click on one as if it were a
  stored span, and saved an id that names no span.
- **Spans stay clickable in span_link's link mode on multi-field pages** when a
  save redraws them after the link type was chosen.
- **OTel traces in the current GenAI conventions arrive with their messages.**
  Messages in `gen_ai.input.messages` / `gen_ai.output.messages`, on the
  `gen_ai.client.inference.operation.details` event or the per-message events,
  or in OpenLLMetry's and OpenInference's indexed attributes were not read, so
  those traces had no conversation. `execute_tool` spans become a tool call and
  its result, an `invoke_agent` span's first user message becomes the task, and
  each message appears once although every chat span repeats the history.
- **A trace exported in several batches becomes one complete item.** An OTel
  SDK exports spans as they finish, so the agent span usually arrives last.
  Every batch after the first was refused as a duplicate item; later batches
  are now merged by span id and the item is updated, keeping its annotations,
  and the merged version is the one restored after a restart. Only items an
  OTLP batch created are updated, and an annotated trace takes only batches
  that add turns after the annotated ones.
- **Flat OTel span exports are ordered by their ISO `start_time`.** It was
  ignored, so spans exported out of order showed out of order.
- **The four agent-trace examples that receive traces accept them again.**
  `sdk-capture`, `continuous-eval`, `automation-loop` and
  `langchain-integration` set no `api_key`, and since ingestion started
  refusing unauthenticated posts by default they refused every post. They now
  set `allow_unauthenticated: true`, marked as demo-only.

## [2.15.0] - Agents in Live Studies, New Annotation Types and Protocols

The MCP server, rebuilt. Agents can annotate a live study
as declared machine annotators and run it as operators, over HTTP at `/mcp`
with tokens or OAuth. Also five annotation types, protocols from published
studies, and three sign-in fixes, one of them GHSA-w8g6-25f8-rx4h. The
[release notes](docs/releasenotes/v2.15.0.md) list the breaking changes.

```bash
pip install --upgrade 'potato-annotation[mcp]'
```

### Changed (breaking)

- **Agents record annotations only as declared machine annotators.**
  `submit_annotation` no longer takes `username`. A token is bound to a
  `machine_annotators` id with `potato mcp issue-token --machine-id`, and a
  token without one cannot record annotations. Writes go through the
  browser's own save path, so both the annotator and the item side are
  updated, and agreement, MACE and IRT keep the machine apart from people.
- **Every tool is named `potato__<method>`** on every transport. The `live_`
  prefix is gone. `list_items` is now `search_items`, and operator tools take
  `annotator` instead of `username`.
- **The MCP server runs on the 2.x SDK.** The `mcp` extra needs `mcp>=2.3`
  and Python 3.10. Potato itself still installs on 3.9.
- **Operator tools show annotators as stable pseudonyms**
  (`annotator_3f9a12c4`) unless `mcp.expose_usernames: true`.
- **`mcp.tools` refuses at startup** a renamed tool, and a tool that records
  annotations when no machine annotator is declared.
- **In a study with MCP on, a declared machine annotator's id no longer signs
  in on the web.** The simulator's `llm` and `agent` strategies sign in
  through `/register` and `/auth`, so against such a study their declared ids
  need `web_login: true` on the entry. Studies without MCP are unchanged.
- **`multiselect` checks `display_config` at startup.** It must be a mapping,
  and `num_columns` a whole number from 1 to 12. A config with
  `num_columns: "3"` or `0` used to boot and produce a broken grid; it now
  stops with an error naming the scheme.

### Added

- `/mcp` in the study server: Streamable HTTP, stateless, with `tools/list`
  filtered to what each credential can call. Turned off with
  `mcp.http.enabled: false`.
- OAuth 2.1 for remote connectors (`mcp.oauth`): an admin approves each
  connection on a consent page and picks the machine annotator, role, tools
  and lifetime. PKCE S256, client ID metadata documents, optional dynamic
  registration, rotating refresh tokens whose reuse ends the grant, and a
  grants page at `/admin/mcp/grants` with `potato mcp grants` and
  `potato mcp revoke-grant`.
- Machine annotators go through the study's phases. Consent and survey pages
  are answered with `get_current_page` and `submit_page`, and training is
  graded. `machine_annotators.phases` switches phase types off for machines,
  and `show_when` on `participant.kind` shows a page only to machines or only
  to people.
- Annotator tools: `get_task_spec`, `get_current_page`, `submit_page`,
  `get_next_item`, `get_annotations` and `propose_annotation`, which opens an
  inline review form in clients that support MCP Apps. `submit_annotation`
  validates every answer against its scheme, accepts spans, batches of up to
  50 items and `dry_run`.
- Operator tools: `search_items` (unannotated, disagreed, by annotator, by
  machine label), `get_item_disagreement`, `get_annotator_quality`,
  `engine_scheme_report`, and `adjudication_queue`, `adjudication_item` and
  `adjudication_submit`. `get_agreement` adds machine-against-human agreement.
- `validate_data` authoring tool; `render_task_screenshot` takes
  `instance_id`; resource templates for one annotation type and one example.
- Agent tokens take `--tools` and `--expires`. `potato mcp config` takes
  `--client claude-code|claude-desktop|cursor|codex` and `--url`.
- Per-credential rate limits (`mcp.rate_limit`), answering 429 with
  `Retry-After`.
- Item content comes back inside an `untrusted_item` object, and the server's
  instructions tell the model to treat it as data.
- Destructive tools ask for confirmation through the client's prompt where it
  has one, and still accept `"confirm": true`.
- A person's review from the MCP review form is stored beside the machine's
  answer, with what the machine proposed when it was corrected, and CSV and TSV
  exports carry `_review_status` and `_review` columns.
- The admin dashboard's Annotators table marks machine annotators.
- New annotation type `affect_grid`: valence and arousal (or any two
  continuous dimensions) rated with one marker on a square or circular pad,
  with axis end labels, ranges, quadrant labels and grid lines. Click, drag,
  touch or use the arrow keys; it stays unanswered until placed, and works on
  survey pages too. With `continuous: {display_field, sample_hz}` it records
  a `[t, x, y]` trace while an audio or video field plays, and replaying a
  stretch replaces it. Agreement scores each axis as interval data, the new
  `affect_trace` export writes the points and traces, and MCP agents answer it
  with `{x, y}`. Example: `examples/classification/affect-grid/`.
- `ranking` takes `top_k`: the annotator orders only their top N, in a "Your
  top N" box above the unranked labels, and the answer names only those N.
  Agreement and training read the unranked labels as one tie below them.
  `allow_ties` now works: `=` ties an item with the one above it, stored as
  `B,D=A,C`. `/updateinstance` answers a ranking order with an unknown or
  repeated label, an empty place, a tie the scheme does not allow, or more
  than `top_k` items with a 400, from any writer. This applies to rankings
  without `top_k` too; the page drops unknown labels when it restores an
  order, so re-saving an older answer from the page still works.
- `multiselect` takes `max_selections`. A tick past the cap is undone with a
  message saying why, and `/updateinstance` answers an over-cap save with a
  400 and writes nothing. `hierarchical_multiselect` gets the same server
  check; its cap was only enforced in the browser.
- Span schemes take an `attributes:` block, the one image and video objects
  already use, for values such as a claim's stance. Each span shows a chip
  with its values that opens an editing panel, a missing required value blocks
  Next, and adjudication, Parquet and Hugging Face export, agreement, the
  collaborative merge and MCP carry the values. A value that does not fit
  the scheme keeps the span's stored one, and MCP refuses a span left without
  a required value.
- `triad_test` items can carry an `image`; `show_names: false` hides the
  caption.
- Points on video frames: `point_marks: true` in frame, keyframe or combined
  mode places marks by clicking the picture, several per frame, stored as
  fractions of the picture. `tracking_options.tools: [bbox, point]` adds
  point tracks. The new `video_points` export writes them, agreement reports
  the distance between paired points, and prediction files can suggest them.
- Audio description: `speech_activity_key` shades speech on the video
  timeline and a double-click on a gap makes a segment that fills it.
  `description_fit` shows each segment's estimated speaking time against its
  length, and `block_on_overflow` blocks Next. `potato transcripts vad DATA`
  writes the speech regions with faster-whisper's Silero VAD. Hotlinked
  media (an `http(s)` URL) is downloaded to a temporary file for it and
  deleted after; `--no-fetch-remote` skips those items. Downloads from
  loopback and private-network hosts are refused unless
  `--allow-private-hosts` is given.
- `pre_annotation` export format for two-stage studies: one study's answers
  (majority, consensus, or one annotator's) become the next study's
  `pre_annotation.predictions_file`, span attributes included when the
  annotators agree on them. The labeling engine's `static` source reads the
  same file.
- `trajectory_eval` takes `step_notes: always`, which gives every step a note
  box that survives re-marking the step.
- `bws` over each item's own options. `options_field` names an item field
  that lists 2 to `tuple_size` options, and the item stays on the page while
  the annotator picks the best and worst of them. Options can be text or
  images (`option_type: image`). Scoring counts options that share an `id`
  as one across items, and a translation study gets one score per system.
  The admin scoring tab, `python -m potato.bws_scoring` and the training
  export read these options.
- `error_span` loads earlier errors through `pre_annotation`, for studies
  where raters correct an earlier MQM annotation. A click on a highlight or
  its Edit button reopens the error with its type and severity, and selecting
  other text moves it. Earlier errors are stored with `prior: true`, and the
  ones a rater changed also get `revised: true`.
- `error_span` no longer needs `error_types`. A scheme without them asks for
  a severity only, as Contrastive ESA does.
- `span_units` on a span scheme snaps each selection to whole units. The
  units are words (`span_units: words`) or the clauses or tokens listed in
  an item field, as strings or offsets. A click inside a unit marks that unit.
- Parent shapes on `image_annotation`. An attribute with `type: shape` names
  another shape on the same image as the shape's parent, chosen from a list
  or by clicking it. `contained: true` blocks Next while a child lies outside
  its parent, and `ordered: true` numbers each parent's children 1, 2, 3.
  While a drawing tool is armed with a child label, a drag that starts on a
  possible parent draws a new shape instead of moving the parent.
- `lock_after_answer` on any scheme adds a **Lock in answer** button.
  Questions whose `display_logic` reads the scheme stay hidden until the
  annotator locks the answer. From then on the server refuses, with a 409,
  any save that would change or clear it.
- `record_audio`, a new annotation type. The annotator records a clip for
  each item, listens back, and can record again. Clips are stored under the
  output directory and played only to the annotator who made them and to
  admins. `potato recordings export` copies them into another task as items
  for other people to rate.
- `click_reveal`, a new annotation type. The item's image starts blurred, and
  each click shows a sharp circle around the point clicked, up to
  `max_clicks`. Each click is stored with its position and time.
- The `skeleton` tool on `volume_annotation` traces neurons and other
  branching structures as nodes with a label, a radius and a parent. The new
  `swc` export writes each traced skeleton as an SWC file in the volume's
  units, and a label's `swc_type` sets its nodes' SWC structure type.
- `tap_along`, a new annotation type. While a clip plays, each key press (or
  tap on a button) is stored with its time in the audio, with a key per tap
  type, such as `beat` on the space bar and `downbeat` on `d`.
- `cursor_reveal`, a new annotation type for mouse-tracking reading. The text
  is blurred except for the words near the pointer, and the pointer path is
  stored with timestamps, the word under it and each word's dwell time.
- `tiered_annotation` tiers with `value_type: text` hold typed text, such as
  a gloss or a HamNoSys string, entered in a box for the selected
  annotation. `suggestions` offers values from a lexicon, and with
  `suggestions_only` the server refuses a save whose value is not one of
  them.
- An `event_annotation` argument with `multiple: true` takes several spans,
  for a participant written in separate places. The event stores one
  argument per span.
- An `instance_display` field takes `display_logic`: it stays hidden until
  annotations meet the rule, as a scheme does. A per-item comprehension
  question can then appear only after a `cursor_reveal` reading.
- `cursor_reveal` takes `finish_button`: the reading is stored when the
  reader presses it, so questions gated by `display_logic` `not_empty` on the
  reading appear only after the passage has been read. `hide_after_finish`
  (on by default) hides the text then.
- Relations between video tracks are scored in the agreement report
  (`relation_f1`, with and without frame ranges, and per relation), over
  tracks matched across annotators by position. The new `scene_graph` export
  writes them as scene-graph JSON, a CSV table and, optionally, one line per
  frame.
- Clicking a slider's handle in place, or pressing Enter or Space on it,
  answers with the starting value. An untouched `slider`, `vas`,
  `confidence` or `soft_label` stores nothing, so agreeing with the start
  used to need a drag away and back.
- `radio` takes `display_config.num_columns`, as `multiselect` does, to lay
  a long list of options out in a grid instead of one column or one
  wrapping row.
- `video_annotation` tracking schemes take `relations`: predicates between
  two tracks over a frame range, for scene graphs. A panel under the video
  adds them, and they are saved with the tracks.
- `potato export` runs the export CLI (`python -m potato.export` still
  works). Error messages and docs already named it, and the CLI rejected it
  as an invalid choice. `python -m potato.recordings` runs its CLI too; it
  printed nothing and wrote nothing.

### Fixed

- `python -m potato.bws_scoring` found no annotations. It read
  `{output_dir}/{annotator}.jsonl`, which Potato does not write. It now reads
  each annotator's saved state the way `potato export` does, resolves paths
  against the config's folder, and rebuilds `bws_config` tuples from their
  seed, so its scores match the admin scoring tab. It also scores a scheme
  with `options_field`.
- An `affect_grid` save from the web is checked as an MCP save is. A point off
  the pad, an axis that is not a number, or a value that is not a point was
  stored with 200, and "hello" made the `affect_points` export come out
  empty. Such a save now gets a 400 and nothing is written, in every
  `/updateinstance` format; the continuous trace is checked the same way.
- `username` on `submit_annotation` is refused over `/mcp` and through
  `potato mcp connect`, as it was on `/api/mcp/tools/submit_annotation`. The
  MCP SDK dropped the argument the tool no longer lists, so the call
  succeeded and recorded the work as the machine id.
- A destructive tool granted in `mcp.tools` but not in `mcp.destructive` is no
  longer listed to any credential, since every call to it is refused. The
  server warns at startup that it is missing.
- `get_example` returns its `name` as the directory it accepts, takes a bare
  directory name such as `likert` when one example has it, and its hint
  shows the `examples/...` form `list_examples` returns.

- A `symbolic_association` tier's child kept the times it was drawn with,
  anywhere inside its parent, and a parent could have several. The docs and
  ELAN give the child the parent's span, one per parent. The page now
  stores it on the parent's span, moves it with the parent, and refuses a
  second child; the server refuses a save with two children on one parent
  or a child off its parent's span.
- EAF and TextGrid exports wrote a tier value as stored. A number or list
  value stopped the whole export with a TypeError, and a control character
  made an EAF file that XML parsers reject. Values are now written as text
  with those characters removed. A text tier's empty value exports empty
  instead of the tier's name.
- The one-input `/updateinstance` format (`schema`, `type: label`, `state`)
  skipped the answer checks the other save formats run for `record_audio`
  and `click_reveal`, so a recording another annotator owned or a click
  outside the image was stored with 200. It now runs the same checks.
- The `confidence` docs named `slider_min` and `slider_max`; the scheme reads
  `min_value`, `max_value`, `step`, `left_label` and `right_label`.
- `POST /submit_annotation` stored every bare value under the label
  `text_box`, whatever the scheme type. A bare value is an answer sent
  without a label (`{"pick": "C,A,B"}` rather than
  `{"pick": {"rank_order": "C,A,B"}}`). Because the ranking widget and the
  exporters read a ranking from `rank_order`, a ranking order sent as a bare
  value never appeared on the page or in an export. The route also stored
  ranking orders that `/updateinstance` rejects, because the route applied
  no ranking checks to a bare value. Now a bare value goes under the label
  the annotation page saves for the scheme type. For example, a ranking
  order goes under `rank_order` and a radio answer under the chosen option,
  while a text box answer stays under `text_box`. When a value is not a
  valid answer for the scheme, or the scheme type has no bare form, the
  route returns a 400 error and stores nothing from the save. A bare number
  or list for a scheme the config does not define also gets a 400, where the
  route used to drop the value and return 200. No Potato page calls the
  deprecated route, and the change affects only scripts that post to
  `/submit_annotation` directly.

- `potato start` with a config outside the folder it was started from now
  says to start it from the config's folder, with the `cd` command to run.
  The old message gave the resolved paths and no remedy.

- Two spans with the same label and offsets in different `instance_display`
  fields shared one id. Deleting either removed both from the page, and
  `span_link` could not link them, since picking the second deselected the
  first. Span ids in a field now name the field; stored ids are unchanged.
- A span saved before span ids named their field could not be deleted by
  the page, which rebuilt it with the new id: the delete answered 200 and the
  span came back on reload. A delete that names no id, or an id the span was
  not stored under, now matches the span by label, offsets, field and page.
  Through the `schema`/`state` format, a delete that sends neither an id nor
  a `target_field` removes the span at those offsets in every field.
- Two PDF region anchors with the same label, on different pages or side by
  side, were one span: every region is stored at offsets 0-0, and saving the
  second box replaced the first. Each region now keeps its own id.
- A static labeling-engine source read a one-line JSON Lines predictions file
  as a map and gave its item nothing.
- `image_region` resolves a bare file name through `media_directory` like the
  other image displays, in both its string and object forms.
- `video_annotation`, `audio_annotation` and `image_annotation` load a bare
  file name such as `clip.webm` from `media_directory`, whether it is in the
  item text or in `source_field`; `spectrogram_annotation` and
  `tiered_annotation` do when it is in `source_field`. The browser used to
  request `/clip.webm` and leave the player empty, and `tiered_annotation`
  rejected the name as an invalid URL.
- `potato label migrate-config` pointed the `static` source at a
  `pre_annotation.predictions_file` it could not read.
- A pre-annotation on a likert with no `labels` selected nothing.
- Adjudication dropped spans' discontinuous parts and entity links, and the
  Hugging Face spans dataset's `label` column was always empty.
- `segment_schemes` showed nothing in video `segment` mode; tracking boxes
  vanished from the overlay when playback paused; K threw on a video with no
  audio track; segment and keyframe labels in the annotation list were not
  escaped.
- `hierarchical_multiselect` could store more labels than its cap when
  `auto_select_children` ticked a parent, and built its tags as HTML from the
  label text. A stored ranking put the labels it didn't mention at the top.
- `trajectory_eval` step cards, buttons and note boxes had no borders or
  muted backgrounds: their CSS wrapped the hex colour tokens in `hsl()`.
- Two video toasts in a row drew on top of each other.

- After a restart, decided items dropped out of the adjudication queue, so the
  completed view was empty and a decision on disk could not be opened.

- `add_items` with an id the study already had added the items before it and
  then answered 500. It now checks every id first and adds nothing.

### Security

- **A sign-in that leaves out the password no longer succeeds**
  (GHSA-w8g6-25f8-rx4h, affects 2.14.2 and earlier). With `require_password`
  on, which is the default, `POST /auth` without a `pass` field signed in as
  any registered user. Both password backends treated a missing password as
  a passwordless sign-in, and OAuth and SAML tasks with `allow_local_login`
  were affected through their local accounts. A missing, empty or non-text password is now
  refused before the backend is asked. Reported by Hinoki Security.
- **A crowd study link no longer signs in as an account that has a password
  or SSO identity.** With URL-direct login (Prolific, MTurk and other
  panels), the link's worker id started a session under any existing
  account, so `?PROLIFIC_PID=<a researcher's or admin's username>` signed
  in as them with no password. The link now works only for passwordless
  worker accounts.
- **A study that signs workers in from their link no longer accepts
  `/register`.**
  Anyone who knew a worker's id could register it with a password before the
  worker arrived. The worker's link then opened that account, so the
  registrant could read and change the worker's answers. With the link fix
  above, the worker would have been locked out instead. These studies show no
  registration form, so only a direct POST reached it. Set
  `login.allow_registration: true` to accept registration on such a study,
  for example to run the simulator against it.

Found by an audit of the MCP surfaces and an end-to-end run with real
clients before release. The first four affect 2.14.x.

- **Attention-check and gold items no longer carry their answer to the
  annotation page.** The expected answer was copied into the item store with
  the item, so the page's item data held it. Quality control keeps its own
  copy and grades from that.
- **A participant can no longer move themselves to another experimental
  condition.** An answer posted under `condition.<factor>` replaced the
  assigned level in `show_when`. Only a question the config declares may now
  carry that name, and the same holds for the new `participant.kind`.
- **`potato mcp connect` sends the token only to the study.** It followed
  redirects with the `Authorization` header, so a sign-in gateway in front of
  a study received the token. It now refuses redirects, and plain http other
  than to localhost.
- **`export_data` over MCP stays in the exports folder.** Exporter options
  that name a path (`corpus_dir`, `synonyms`, `filename` with a folder) wrote
  or read outside it. Those are refused, and so is publishing to the Hugging
  Face Hub. The reply lists files relative to the exports folder, with
  annotators pseudonymized.
- In a study with MCP on, a person can no longer sign in under a declared
  machine annotator's id. With `require_password: false` the sign-in form
  accepted it, and single sign-on and crowd links never checked, so a person
  shared the agent token's state and their answers and adjudications counted
  as the machine's. Every way of starting a web session now refuses the id
  unless its entry sets `web_login: true`; `web_login: false` does the same
  in a study without MCP.
- `validate_config` at `/mcp` checks the YAML with the server's environment
  sealed and without reading files it names. Expanding `${VAR}` would have
  quoted the admin key back to any credential.
- Authoring tools at `/mcp` are served only when named in `mcp.tools`, and a
  credential's `--tools` limits them like any other tool.
- A machine annotator gets items stripped as a browser does, training
  questions without their answers, and proposes only for items it was given.
- A credential's permissions come from its role only, never from a username
  matching the token's name.
- The OAuth consent page offers a signed-in user only roles whose permissions
  they hold. Refresh requires `client_id`, a lowered `max_role` lowers live
  grants, and `allowed_client_hosts` also closes dynamic registration.
- `potato mcp connect` lists only the tools the credential can call, as `/mcp`
  does. It listed the token's tool set without the role's limits.
- `export_data` returns `output` as the caller wrote it. Pseudonymizing it
  confirmed a guessed username.
- `/mcp` answers POST only; an open event stream held a server thread.
- `potato deploy` leaves the MCP pseudonym key, agent tokens and call log
  (`.mcp_state_key`, `mcp_tokens.json`, `mcp_audit.jsonl`) out of bundles,
  images and Space repositories, so a token issued against a local copy does
  not open the deployed study.
- `validate_config` at `/mcp` refuses YAML anchors and configs over 512 KB.
  Nested aliases a few hundred bytes long ran the server out of memory.
- The OAuth sign-in slows repeated wrong admin keys, client metadata fetches
  have a 10 second wall clock, dynamic registration is capped per address, and
  6to4, Teredo and site-local IPv6 addresses are blocked.

From GitHub code scanning. All of these affect 2.14.x.

- **Trace ingestion wrote a file wherever the trace id pointed.** With trace
  ingestion on, `POST /api/traces/otel` with a `traceId` of
  `../annotation_output/alice/user_state` overwrote that annotator's state.
  Ids are now cleaned into a file name inside the traces folder.
- **Codebook markdown could stall the server.** A 2 KB heading line took 10
  seconds to render, longer ones minutes, and the whole process waited. The
  patterns now run in linear time, and markdown is capped at 256,000
  characters per request.
- **`/admin/api/export` writes only inside `<output_annotation_dir>/exports/`.**
  `output` accepted any path, and an unknown `format` was made into a folder
  before it was checked. Both are a 400 now. For `huggingface`, `output` is
  still the Hub repo id.
- `/register` no longer tells an anonymous visitor whether
  `<path>/user_state.json` exists for a path-shaped username.
- Error responses no longer carry exception text. About 100 handlers returned
  `str(e)`, which could hold file paths, connection details or a provider's
  error body; they log the error and name the operation that failed. Episode,
  spectrum and display errors that keep their message show file names
  instead of absolute paths.
- The web proxy no longer reports the address a blocked host resolved to.
- **The `node/` package is removed.** Its script built instance-text
  highlighting as HTML from unescaped words. No page loaded it: the
  `<script>` tag that pointed at it from jsDelivr was only printed by the
  v1 templates, which nothing renders any more, and keyword highlighting
  moved to `span-core.js`. `customjs`, `customjs_hostname`,
  `--with-custom-js` and `--custom-js-hostname` are now ignored, and
  `potato validate` reports the two keys when they are set.
- **`potato deploy` checks the server's SSH host key after the first
  connection.** The SSH client accepted any host key on every connection, so
  a machine between you and a deployed server could pose as the server and
  receive the environment file with the admin API key. The first connection
  to a new server now records the server's host key in
  `.potato/secrets.json`, and a later connection that presents a different
  key stops before Potato sends anything. Deployments made before this
  release record the key on their next connection.

## [2.14.2] - MCP SDK Version Fix

Fixes the MCP server, which crashed on start in a fresh
`pip install 'potato-annotation[mcp]'`.

```bash
pip install --upgrade 'potato-annotation[mcp]'
```

### Fixed

- **`pip install 'potato-annotation[mcp]'` installs an SDK the server can
  run on.** The extra asked for `mcp>=1.2.0`, which now resolves to mcp 2.x.
  That release removed `mcp.server.fastmcp`, so `potato mcp serve` and
  `potato mcp connect` crashed on start with a `ModuleNotFoundError`. The
  extra now asks for `mcp>=1.2.0,<2`, and in an environment that already has
  mcp 2.x both commands exit with a message that says to install a 1.x
  release.

## [2.14.1] - Security Fixes, Collaborative Sessions and Keyboard Shortcuts

Five security fixes, live collaborative sessions, and fixes for keyboard
shortcuts that two schemes, or a scheme and a viewer, could share on one page.
The upgrade notes in the [release notes](docs/releasenotes/v2.14.1.md) list the
changes that can affect existing scripts and configs.

```bash
pip install --upgrade potato-annotation
```

### Added

- `prior_answers` shows each annotator their own answer to an earlier survey
  question on every annotation page. A study can ask for a definition in a
  prestudy and show it back, in a box the annotator opens with a click, while
  they label. The answer comes from the participant's saved state, so it
  follows them to another browser or device. Answers are escaped as HTML.
  Pocket Mode shows the same boxes above its cards. A likert answer shows its
  place on the scale with the end labels, as in `4 of 7 (1 = No trust,
  7 = Full trust)`, instead of the bare point.
  See `docs/workflow/prior_answers.md` and `examples/advanced/prior-answers/`.

- Painting points for `segment_3d` in the point cloud viewer. A brush labels
  every point within its radius on screen, a lasso labels the points inside an
  outline, and Erase or Shift + drag removes labels. Each class is saved as one
  `segment_3d` object, and a point moves to the class painted last. Painted
  points take their class colour, and a hidden class is left out of the view
  and cannot be painted over. The new `brush_size` key sets the starting
  radius. A scheme with `segment_3d` now loads the cloud as one buffer, up to
  `max_points`, instead of as an octree, unless it sets `lod: true`.

- Live collaborative sessions. Several annotators label the same item
  together, with one shared answer per item, saved under a team user. Members
  can follow a leader's view or move to other items on their own. Simultaneous
  saves are merged, and by default, when two members change the same thing,
  the later change wins and the other member can undo it. A side panel lists
  who changed what on each item, holds notes only their author sees, and has
  team discussion, chat and quick polls. Turned on with the `collab:` block; see
  `docs/advanced/collaborative_sessions.md`.

### Fixed

- The MCP `get_config` tool returned every nested secret in plain text: AI
  endpoint API keys, `database.password`, crowd-platform tokens, OIDC client
  secrets and the password in `authentication.database_url`. It removed only
  `secret_key`, `admin_api_key` and the `mcp` block. Putting a key in
  `${VAR}` did not help, because the variable is expanded when the config
  loads. The tool now redacts secrets at every depth: values under
  secret-named keys (lists and mappings included), URL passwords, tokens
  used as a URL's user, secret query parameters, webhook URLs,
  `AccountKey=` in connection strings, and the value of any secret-named
  environment variable wherever it appears in a string.

- FiftyOne `media="reference"` refused to serve only `/`, a disk root and the
  home directory. Images in `/Users/alice` and `/Users/bob` gave
  `media_directory: /Users`, and `/media/` needs no sign-in, so every home
  folder on the machine was open to anyone who could reach the port. It now
  also raises an error for a top-level folder, any user's home folder or a
  folder that contains your own, a folder directly in your home folder such
  as `~/Documents`, and a whole mounted drive.

- The web agent proxy (`/api/web_agent/proxy/<url>`) could be made to fetch
  loopback and internal addresses and return the response to any signed-in
  annotator (GHSA-hh7f-fmp2-c679). It checked the hostname once, then let
  `requests` follow redirects without checking them, and it allowed a name
  that did not resolve. A URL such as `http://127.0.0.1:8080\@x.invalid/`
  passed the check as `x.invalid` and connected to `127.0.0.1:8080`, because
  Python's URL parser and urllib3 split the address at different characters.
  The proxy and `/api/web_agent/check_frameable` now fetch through the same
  guard as `/api/audio/proxy`. It blocks names that do not resolve, connects
  to the address it checked and checks every redirect. Proxied pages are
  capped at 50 MB. A name that does not resolve now gets 403 instead of 502.

- The shared URL guard passed the caller's URL through unchanged for a host
  in `media_url_allowlist`. With an allowlist set,
  `http://127.0.0.1:8080\@media.example.org/` passed as the allowlisted host
  and `/api/audio/proxy` fetched from `127.0.0.1:8080`. The guard now blocks
  any URL where Python's URL parser and urllib3 find a different host or port.
  The `Host` header it sends upstream no longer includes a `user:password@`
  part from the URL.

- `text_as_image` left the item text on several surfaces. Potato now refuses
  to start when it is combined with grid view, Boundary Lab, Solo Mode, chat
  support or `keyword_highlights_file`, each of which shows annotators the
  text or sends it to a chatbot for them. The review queue and sessions previews are empty while the feature
  applies, `/api/keyword_highlights` returns nothing, and the AI keyword
  assistant answers HTTP 409, since its suggestions quote the item.
  Adjudication shows the adjudicator the picture instead of the text, and its
  queue and similar-item previews are empty.

- In Pocket Mode, each new card slid in from 24px to the right. For the
  length of the animation the page was wider than the screen, and on a phone it
  could be panned sideways.

- Pocket Mode in dark mode drew dark text on dark cards, so the item text, the
  question and the answer options were hard to read. The text and border
  colours now follow the theme like the card backgrounds do.

- Pocket Mode could not start without a connection, though the docs said it
  could. Its service worker was registered with the scope `/pocket/`, which
  does not include the page at `/pocket`, so a reload with no network showed
  the browser's offline error. The page's own offline fallback could not run
  either: it needed the task description, which comes from the request that
  had just failed. Pocket now opens offline on the batch it last fetched, for
  the account that fetched it. A phone that has signed out, or where another
  account has signed in since, gets a message instead of that batch.

- On a phone shared by several annotators, Pocket's unsent saves went up under
  whichever account was signed in when they were sent, so one person's answers
  could be stored as another's. Each queued save now records its account and
  is sent only while that account is signed in. When someone else opens
  Pocket on the phone, the sync chip shows for a few seconds how many saves are
  waiting for another account.

- An AI endpoint's `api_key` (in `ai_support`, and in other endpoints built the
  same way) written as `${VAR}` with VAR unset was sent to the provider as the
  literal text `${VAR}`, so the server started normally and every AI call
  failed with a 401. The key is now treated as missing: the endpoint uses its
  own environment variable (such as `OPENAI_API_KEY`) if that is set; otherwise
  the server logs which variable is unset and runs with AI support off. The
  live web agent and the coding agent's Anthropic and OpenAI backends read
  `api_key` the same way and now fall back to their environment variable too.
- In Firefox, answers on consent, instructions, prestudy and poststudy pages
  never reached the server, so a required question blocked the annotator with
  "Navigation failed. Please try again." The Firefox-only instance_id fix
  found no id on these pages and set the page's synthetic `__phase_page__` id
  to null, and `saveAnnotations()` sends nothing without an id. The fix now
  skips phase pages and never sets an empty id.
- `sequential_key_binding` could give two schemes on one page the same key.
  The key allocator never reserved triage's `1`, `2` and `3`, reserved `a`–`d`
  for BWS's worst column while BWS bound `q w e r`, ignored `key_value` on
  schemes it was not allocating, and gave a Likert scale no keys at all, so a
  Likert listed after a radio bound `1`–`5` over the radio's keys. It now
  reserves the keys each of those schemes binds and allocates Likert points
  like labels. A BWS tuple of five or more bound `e` to two worst tiles;
  each tile now has its own key, along the number row and the row below it.
  When two schemes fix the same key, a warning names them. The BWS docs listed
  `a`–`d` for worst and now list `q w e r`.
- `sequential_key_binding` could also give a label a key that an image,
  video, audio, point-cloud, rollout or interval viewer on the same page takes
  first, so the label shortcut did nothing or fired along with the viewer's
  action. Beside an image with the bounding-box tool, a second radio got
  `q w e r t`, and `r` picked the tool.
  The allocator now skips each viewer's keys and warns when a `key_value` is
  one of them. Two examples, `image-ai-detection/config-image-rating.yaml` and
  `image-vllm-rationale`, bound their vehicle label to `v`, the image select
  tool; it is now `c`.
- A numeric label `key_value` (YAML `1`) made the video player throw on
  every key it did not handle, and never matched in image or audio
  annotation. An uppercase one needed Shift in image and spectrogram
  annotation and never matched in audio. Audio's `1`–`9` picked labels by
  position even when a label set that digit as its `key_value`; the
  `key_value` now wins. Image, video, audio and volume annotation now keep a
  key they act on from also ticking a radio or checkbox label bound to it.
  Rollout evaluation takes only the digits it has panels for. Radio,
  checkbox and span labels whose keys differ only in case now count as one
  key, and the second gets the duplicate warning. Triage accepts a numeric
  `accept_key`, `reject_key` or `skip_key`, and spectrogram annotation no
  longer fills in a digit that another label sets. The video player no
  longer logs every key press to the browser console.
- Episode annotation listed `p`, `r`, `v` and each phase's `key_value` in its
  shortcut help, but none of them did anything. They now pick the tool or
  phase while focus is inside the episode. The episode docs said phases get
  `1`–`5` by default; a phase has a key only when it sets `key_value`.
- With `manifest_field` set, rollout evaluation reads the panels from the
  manifest and ignores `streams`, but the key allocator counted `streams`, so
  a sequential radio could get a digit that picks a panel. It now keeps all of
  `1`–`9` free for the rollout whenever `manifest_field` is set.
- Label shortcuts on radio, checkbox, Likert, span, pairwise and BWS questions
  fire when the key is released, so a widget that handled the key when it was
  pressed could not stop them. On a page with a triage question, pressing `1`
  accepted the item and also ticked a radio label bound to `1`; a digit on a
  focused card in a card sort moved the card and ticked the label; Ctrl+C
  ticked a label bound to `c`; and typing in a dropdown or an editable text
  region ran shortcuts. A label shortcut now fires only if the key went down on
  this page with no Ctrl, Cmd or Alt held, focus is not in a text field,
  dropdown or editable region, and no other control on the page handled the
  key. The left and right arrow keys also no longer change items while a
  dropdown or editable region has focus.
- On a video or audio page, the left and right arrows seeked 5 seconds and also
  moved to the next or previous item, and an arrow on a focused range-slider
  thumb moved the thumb and changed the item. The arrows now change the item
  only when no other control on the page handled them, so they seek on video
  and audio pages, as the video and audio docs describe, and move the thumb on
  a range slider.
- The point cloud viewer stored hidden classes under one browser key for every
  scheme in every project, so hiding `car` in one point-cloud scheme hid `car`
  in every other point-cloud scheme opened in that browser. It is now stored
  per scheme and project, as in image and video annotation.
- The point cloud docs listed `h` (hide the armed class) and `Shift+H` (show
  only it), but the viewer ignored both keys. It now handles them as image
  annotation does, and lists them with the other shortcuts. A class whose
  `key_value` is `h` or a tool key now gets a warning that the viewer keeps the
  key; the old warning said the class kept it, which was wrong for tool keys.
- A point cloud class bound to `,` or `.` never got its key, because the viewer
  uses both to step through annotations, and the generator did not warn. It now
  warns for each key the viewer handles before the class keys. When the viewer
  takes a key only some of the time, the warning says when: `q`, `e`, `Delete`,
  `Backspace` and `Escape` while an annotation is selected; `[` and `]` in a
  sequence; `f` while an annotation in a sequence is selected; `-` and `=`
  while the paint tool is armed. Two classes on one key now get a warning that
  names both and says the first keeps the key.
- A point cloud class with `key_value: 0` never got the `0` key. YAML reads `0`
  as the number zero, which the viewer and the generator both treated as "no
  key". Both now bind it.
- The multirate fix changed `styles.css` without changing its version number,
  so a browser that had the file cached kept the old rules, including those for
  each item's label cell in a multi-column multirate. The version is now bumped.

- `potato mcp connect` dropped the argument descriptions of the live tools,
  so an agent saw that `live_submit_annotation` takes an `annotations` object
  but not the `{schema: {label: value}}` shape. The descriptions now reach
  the tool's input schema.
- `list_config_keys` and `list_examples` returned an empty list when a filter
  matched nothing, which read the same as "there are none". A config key
  category now matches without case or as a substring (`auth` finds
  `Authentication / Login`), and a filter that matches nothing names itself
  and lists the values it accepts.
- MCP `live_delete_annotations` cleared an annotator's answers but left them
  on the item, so the item still counted them toward its completion and
  `live_get_item` and `live_list_items` still listed them. The delete now
  takes them off the item too, as clearing every answer in the browser does.
  An unknown `instance_id` now answers 404, as an unknown username does,
  instead of "deleted".
- Three live MCP tool summaries described results the tools do not return.
  `live_get_item` returns the item's data and its annotators' usernames, not
  their answers; `live_list_items` returns usernames, not counts; and
  `live_get_status` reports no health check.
- `potato deploy pull` left its archive or database snapshot in the host's
  `/tmp` when the download failed. Both are now removed either way. When the
  snapshot could not be handed to a login that is not root, the error said
  the database could not be snapshotted; it now says what failed.
- `potato deploy up --provider heroku --heroku-registry` kept the image it built
  with local Docker, about 1 GB per deploy. It now deletes the local copy
  after pushing it to Heroku's registry, and after a push that fails.
- `text_as_image` drew ü, ß, „ and other letters outside ASCII as boxes,
  because Pillow's default font has ASCII glyphs only. Potato now draws with
  DejaVu Sans, Arial or Liberation Sans when the system has one, and the new
  `text_as_image.font_path` key names a .ttf or .otf file. A warning names the
  key when Potato finds no such font. The Docker image adds DejaVu Sans when
  it is built with the new `text-image` extra or with `all`.
- `text_as_image` without Pillow installed returned HTTP 500 on every
  annotation page. Potato now refuses to start and names the new extra:
  `pip install 'potato-annotation[text-image]'`. `potato validate` reports the
  same error, so validating a `text_as_image` config needs the extra too.
- `text_as_image` beside an `instance_display` block that shows text does
  nothing, and the startup warning only said "no effect". The warning now
  names the fields and says that their text stays copyable. Every display
  type except the media, chart and 3D ones gets it, including the trace and
  chat displays.
  `potato validate --strict` stops on it. No config that started before
  stops starting.

### Changed

- MCP `get_config_schema` without arguments returns the top-level key names
  and what is required, not the whole schema of over 200,000 characters.
  Pass `key` (a dotted path) for one key's schema, or `full: true` for all of
  it.
- MCP tool results are compact JSON text, and the tools no longer advertise
  an output schema that said only "an object". The authoring tools except
  `render_task_screenshot`, and the live read tools, are marked read-only;
  `live_delete_annotations` is marked destructive. Every argument of the
  authoring tools has a description, and the server instructions now start
  from a shipped example.

## [2.14.0] - Model Training: 38 Trainers, GPU Servers and SLURM

Model training grows from one trainer to 38, with runs on a GPU server, a
SLURM cluster or a machine Potato cannot reach. The upgrade notes in the
[release notes](docs/releasenotes/v2.14.0.md) list the changes that can affect
existing scripts and configs.

```bash
pip install --upgrade potato-annotation
```

### Model training

- **Runs on a GPU server or another machine.** `model_training.backends`
  names where runs execute: `local` (this machine; `device: auto` picks CUDA,
  then Apple's Metal, then the CPU), `ssh` (Potato starts the run on a host
  it can reach over ssh and streams progress and the model back) and `agent`
  (a machine Potato cannot reach runs `potato training agent` and polls for
  jobs). `potato training check <backend> config.yaml` reports the remote
  Python, its GPUs and any GPU the installed torch has no kernels for;
  `gpus: auto` skips those.
- **Runs on a SLURM cluster.** A `type: slurm` backend reaches the login node
  over ssh, as `ssh` does, and submits the worker to a compute node with
  `sbatch` (`gres`, `time`, `nice`, `partition`, `prelude` and more). Progress
  comes back through a file on shared storage, so the compute nodes never
  need to reach Potato. Only `sbatch`, `squeue` and `scancel` are used, so
  clusters without `srun` or `sacct` work. Cancelling a run, or losing the
  ssh session, cancels the job. A job that hits its time limit or loses its
  node fails the run with that reason.
- **A run started while another is in progress waits its turn** instead of
  being refused: the API answers `202` with its place, and the Runs table
  lists it with a Cancel button. The queue is first in, first out, survives
  a restart, and holds `model_training.queue_max` runs (default 10).
  `"queue": false` keeps the old refusal. Automatic runs do not queue.
- **QLoRA.** `lora: {quantize: 4bit}` (or `8bit`) loads the base model of
  `llm-sft`, `llm-dpo`, `hf-text-classification`, `vlm-sft` or
  `reward-model` in 4 bits and trains a
  LoRA adapter on it; the base weights take a quarter of their bf16 memory
  (not yet measured on a GPU end to end). The run checks for
  a CUDA GPU and a working bitsandbytes first. Transformer runs now log
  their peak GPU memory.
- **Publish a model to the Hugging Face Hub** from its run page. The run's
  model files go up with a model card (trainer, base model, schemes, split
  sizes, held-out score), and the predictions and training data stay. The
  repository is typed twice, private is the default, and the token is read
  from an environment variable on the server. Every push is recorded with
  its commit.
- **37 new trainers** beside `sklearn-text`, 38 in all; five of them are
  bridges that score a model running elsewhere and train nothing. The
  entries below describe the later ones. The first sixteen: Text:
  `hf-text-classification` (also an LLM with LoRA), `hf-token-classification`
  for spans, `setfit`. Images: `hf-image-classification`,
  `torchvision-detect` and `ultralytics-detect` for boxes,
  `torchvision-segment` and `ultralytics-segment` for outlines. Audio:
  `hf-audio-tagger`, which turns frame predictions into segments. LLMs:
  `llm-sft` on free-text answers and `llm-dpo` on binary pairwise
  preferences. Decision models: `decision-calibrate` fits a temperature
  (optionally with a per-option offset) to Jev, OpenJev, laya-serve or Laya,
  `laya-finetune` fine-tunes Laya, and `openjev-finetune` fine-tunes OpenJev
  with `wev train`. Agent traces: `prm-reward`, a process reward model on
  `process_reward` step ratings, whose predictions the scheme's AI pre-label
  button offers ahead of the LLM judge; `llm-sft` and `llm-dpo` also train on
  `trajectory_edit` corrections (write the corrected steps; prefer them to the
  original). `label-studio-ml` trains nothing: it calls an existing Label
  Studio ML backend's `/predict`, so that model's predictions are scored,
  written back and reviewed like a trained one's. The ultralytics trainers
  are AGPL-3.0 and need the licence acknowledged before a run.
- **Every run is scored on held-out items**, with a metric that fits the
  answer: macro-F1 for labels, mAP50 for boxes and outlines, segment F1 for
  audio, token F1 for spans, accuracy for preferences, exact accuracy and
  mean absolute error for sliders. The Runs table shows that score; it used
  to show training accuracy.
- **More prelabels show.** Write-back prelabels now render for audio
  segments, pairwise preferences (on the card the annotator sees under
  `randomize_order`) and model outlines. Span prelabels reach the span
  editor, so they can be edited or deleted, and are saved on Next like every
  other prelabel.
- **Decision models take a `calibration` file**, the `calibration.json` a
  `decision-calibrate` run writes, as an option of a labeling-engine
  `kind: decision` source or of a `solo_mode.labeling_models` entry.
- **More settings are checked by `validate` and at server start.** Both now
  fail on unknown keys under `writeback` and `auto_retrain` (with the intended key
  for a near miss such as `accept_license`), split names other than `train`, `val` and `test`,
  write-back schemes that do not exist, an out-of-range `min_confidence`, an
  `auto_retrain` trainer that cannot train its schemes, and a calibration
  file that is not there. A run on a missing scheme or one the trainer does
  not handle is refused with `400` before its data is gathered.
- **Corrections train, and are never held out.** An item a reviewer gave a
  `correct` verdict goes to `train` in every later run, and so does an item
  pinned with the Catalog's new "Train on these" (for instance the
  `model-found-nothing` slice, once labelled). A run that moved held-out
  items logs how many.
- **A run's split can be kept as a dataset version**, with its human labels,
  from the run page or `POST /admin/training/api/runs/<id>/pin-split`.
- **The model-review report names the run behind each prelabel**
  (`provenance`: run id, trainer, held-out score).
- **Agents resume a dropped bundle download** with `Range` requests instead
  of starting over.
- `assignment_strategy: llm_confidence` now serves the least-confident
  prelabel first, then items with no prelabel. It used to assign at random.
- Fixed: with `model_training.writeback.field` set to something other than
  `predictions` and no `pre_annotation` block, the model-review queue, the
  Catalog's `model-found-nothing` slice and the assist-effect report read the
  wrong field and found no prelabels.
- **Reward models** (`reward-model`): a transformer with one output, trained
  by Bradley-Terry so the preferred response scores higher, from binary and
  scale `pairwise`, `ranking` (Plackett-Luce over the whole order) and `bws`
  answers. A ranking with ties trains on its pairs. Predictions answer the
  scheme's question and carry each option's reward.
- **Learning from disagreement.** `hf-text-classification` with
  `soft_targets: true` trains items that several annotators labelled toward
  their vote split rather than the voted label, and reports the distance
  from that split (`soft_jsd`) and calibration (`ece`). It also trains
  `soft_label` schemes, predicting a distribution that pre-fills the
  sliders.
- **Relations, events and coreference** (`hf-relation`) for `span_link`,
  `event_annotation` and `coreference` schemes: one encoder tags the spans
  and classifies pairs of them. Scored by link F1, argument F1 and CoNLL F1
  (MUC, B-cubed, CEAF-e). When every training answer is a dependency tree
  (directed links, head first), it decodes one tree per item by maximum
  spanning tree and reports UAS and LAS. Before, these schemes were offered the span
  tagger, which found nothing to tag.
- **Conversation trees** (`hf-conversation-tree`) for `tree_annotation`:
  each turn's node answer and the selected path.
- **Interlinear glossing** (`byt5-gloss`): ByT5 learns to segment words into
  morphemes and gloss them, scored by morpheme gloss accuracy.
- **Choosing what to ask next.** `acquisition` on `hf-text-classification`
  and `hf-image-classification` (`margin`, `entropy`, `bald` by Monte Carlo
  dropout, `coreset` by k-centre over embeddings) writes a score on each
  prediction, and `llm_confidence` assignment serves the highest first.
- **More prelabels.** Training predictions now pre-fill ranking, BWS,
  pairwise scale, soft label, interlinear gloss and conversation-tree
  schemes, and relations, chains and events, drawn between predicted spans.
  The annotator's first edit stores every scheme's prelabels, not only the
  edited one's.
- **Whole slides and other large images.** Detection and segmentation runs
  cut slides (`.svs`, `.ndpi`, `.mrxs`, ...) and images of 4096 pixels or
  more into tiles when the bundle is built, train on the tiles that hold
  objects and a sample of empty ones, and predict over tissue only. Tile
  predictions are merged back into one per image, in the coordinates the
  deep-zoom viewer stores. A remote backend downloads the tiles, not the
  slide. Settings are under `model_training.tiling`.
- **Microscopy and maps train the detectors.** A `microscopy` scheme's ROIs
  are trained on each annotated plane, rendered with the viewer's own
  channels, and predicted back as ROIs with their `z` and `t`. A
  `geo_annotation` scheme's features are trained on its GeoTIFF basemap
  (georeferenced from the file's tags, reprojected with pyproj) or its
  image and extent, and predicted back as GeoJSON that the map offers as
  suggestions.
- **Cell segmentation** (`cellpose`): fine-tunes Cellpose 3 or 4 on cell or
  nucleus outlines and predicts polygons. `pip install cellpose`.
- **Box-to-outline refinement** (`sam-finetune`): fine-tunes SAM's mask
  decoder on the study's outlines, then outlines the boxes an earlier
  detection run wrote back.
- **Document layout** (`layoutlmv3`): LayoutLMv3 on the page's words and
  their boxes, labelled by the regions drawn around them. PAGE XML imports in
  `regions` mode now carry the page's words. The weights are CC BY-NC-SA, so
  the licence is confirmed before a run.
- **Vision-language fine-tuning** (`vlm-sft`): a VLM such as Qwen2.5-VL, with
  LoRA or QLoRA, on text answers about images, region captions, grounding
  boxes and points, and GUI clicks. A GUI trajectory gets a verdict suggestion
  per step from where the model would click.
- **Held-out scores for captions, grounding and GUI steps**: token F1 and
  BLEU-4; accuracy at IoU 0.5 and absent accuracy; verdict macro-F1 and
  click accuracy.
- **Speech recognition** (`whisper-asr`): fine-tunes Whisper on the turns
  annotators corrected in a `speech_transcript` scheme and suggests
  corrections for the rest, which pre-fill the correction boxes. The run also
  writes a CTranslate2 copy that `potato transcripts --transcribe
  --asr-model` uses. Scored by word error rate against the corrections,
  reported next to the original transcript's word error rate on the same
  turns.
- **Speaker diarization** (`diarization`): a speech encoder trained with
  permutation-invariant loss on the speaker turns of a `tiered_annotation`
  speaker tier or an `audio_annotation` scheme whose labels are speakers,
  so the same speaker name need not refer to the same person in different
  recordings. Predicted
  turns go back in the scheme's own shape. Scored by diarization error rate.
- **Spectrogram detection** (`torchvision-detect`, `ultralytics-detect`): a `spectrogram_annotation`
  scheme's recordings are rendered as spectrograms the way the widget draws
  them, its boxes trained as image boxes (long recordings tiled), and the
  predictions turned back into `start_s`, `end_s`, `low_hz` and `high_hz`
  for the widget's prefill.
- **3D volume segmentation** (`volume-unet`): a 3D U-Net in plain torch on the
  masks painted in a `volume_annotation` scheme, scored by Dice per label, its
  masks prefilled on the slice views. A NIfTI volume now loads without
  pydicom.
- **Point-cloud detection through your own detector** (`external-3d`):
  writes the annotated scans as OpenPCDet's custom dataset, runs your train
  and predict commands, and reads the cuboids back, scored by 3D AP at IoU
  0.5. Point-cloud prelabels are now checked before the viewer sees them.
- **Video object tracking** (`video-track`): a Faster R-CNN on frames sampled
  from the annotated tracks, its detections linked into tracks, scored by
  MOTA and IDF1, and prefilled as tracks the widget draws in its own pixels.
  A predicted track needs at least `min_track_keyframes` detections (default
  2), because the widget holds a one-keyframe track at every frame of the video.
- **Molecular property models** (`rdkit-property`): a `radio`, `select`,
  `likert` or `slider` question about a molecule trains on Morgan
  fingerprints and RDKit descriptors with logistic regression, ridge or a
  random forest. The structure comes from the item's `molecule` field, or
  from what annotators drew in a `chemical_structure` scheme. A slider's
  prediction is rounded to its step. Needs the `chemistry` extra.
- **Peak picking on spectra** (`peak-cnn`): a 1D CNN on the peaks annotators
  kept in a `peak_picking` scheme, scored by matched-peak F1 within a
  tolerance. Its peaks show as review suggestions marked "model"
  (`prepick.method: model`, or `auto`), and an accepted one is stored and
  exported with `source: model`.
- **Signals** (`signal-cnn`): an InceptionTime CNN on `interval_label`
  answers: whole epochs in epoch mode (sleep staging, scored by macro-F1),
  labelled intervals in free mode (interval F1 at IoU 0.5). Its intervals
  show as pre-annotations "from the model" when the file has none of its
  own. A WFDB record goes into the bundle with its sample and annotation files.
- **Robot episodes** (`episode-model`): a GRU over an episode's recorded
  series with three heads (phase per frame, outcome, reward curve), from
  `episode_annotation` answers; a layer an answer leaves empty is left out
  of its loss. Scored by phase macro-F1, outcome accuracy and reward
  Pearson's r. Its answer pre-fills the episode timeline.
- **Four inference bridges** that train nothing and score, write back and
  review a model running elsewhere, as `label-studio-ml` does:
  `openai-vlm-boxes` (a vision-language model behind an OpenAI-compatible
  API, with `coordinate_format` and `box_order` for its box convention;
  Gemma and Gemini are read y first and per-mille), `hf-inference` (a
  Hugging Face Inference Endpoint or serverless model, for text
  classification, spans or object detection), `roboflow` (hosted or
  self-hosted) and `cvat-nuclio` (a CVAT serverless function). Keys are
  named by environment variable, and Roboflow's is kept out of run logs and error messages.
- **Differentially private fine-tuning**: `dp: {epsilon, delta,
  max_grad_norm}` on `hf-text-classification` and `hf-image-classification`
  trains with DP-SGD (Opacus, installed separately), and reports the epsilon
  spent per epoch and on the model card.
- New settings: `model_training.trainer_params` (per-trainer defaults) and
  `model_training.auto_retrain.accept_licence`.
- New extras: `embeddings` (`sentence-transformers`), `train-text`,
  `train-vision`, `train-audio`, `train-llm`, and `train` for all four. None
  is in `all`.
- New example: `examples/ai-assisted/model-training/`, 160 reviews with gold
  labels the simulator can annotate from, trained with `sklearn-text`.
- The OpenAPI spec lists the 26 training operations under
  `/admin/training` and `/api/training`, marked
  `model_training.enabled: true`, with the agent routes recorded as
  token-authenticated.

### Transcripts

- **WhisperX runs local transcription when it is installed.** `potato
  transcripts --transcribe` uses WhisperX (batched decoding, and word times
  by forced alignment with `--asr-word-timestamps`) and falls back to
  faster-whisper when WhisperX is missing, does not import, cannot run on
  the device, or cannot load the model. A fallback logs its reason, and each
  file's summary names the engine. `--asr-engine whisperx|faster-whisper` picks
  one. A `whisper-asr` run's `ct2/` copy loads in both. WhisperX is a
  separate install.

### Import

- **RTTM** (`potato import -f rttm`): a speaker diarization file, or a folder
  of them, as one item per recording with the turns to correct, on an audio
  timeline whose labels are the speakers or (`--rttm-scheme tiered`) a tiered
  scheme's speaker tier. `--speaker-map` renames speakers and `--media-dir`
  says where the recordings are. The `segments` exporter writes the corrected
  turns back as RTTM.

### Export

- **`segments` format**: one JSONL row per audio or video segment, plus an
  RTTM file per annotator. Recordings that share a file name get distinct
  RTTM ids, and zero-length segments stay in the JSONL but not the RTTM.
- **CoNLL-U HEAD and DEPREL** come from a directed `span_link` scheme over
  the exported spans (head first), with a span that has no head as `root`.
  They were always `_`.

### Security

- **Generated templates no longer go to a directory other local users can
  control.** When the package directory is read-only (an ordinary `pip
  install`, or a container), Potato writes the templates it builds at startup
  to the system temp dir, under a name anyone could compute. It used the
  directory if it already existed, so another user on the same machine could
  create it first, plant a template, and have it run as the Potato user. The
  directory is now named for the user, created mode 0700, and used only if it
  is a real directory owned by that user that nobody else can write to.
  Otherwise Potato uses a fresh private directory and logs why. Potato now
  refuses to start when the temp dir is writable by every user and lacks the
  sticky bit, because another user could then swap the directory after it is
  checked; set `POTATO_GENERATED_TEMPLATES_DIR` to a private directory in that
  case. Affects 2.13.1 and earlier.
- **The generated admin API key is never logged, and its file is private.**
  When `{task_dir}/admin_api_key.txt` could not be written, the key was
  logged in full. The log now says to set `admin_api_key` or
  `POTATO_ADMIN_API_KEY` instead. The file is written mode 0600, and a file
  an earlier version left readable by others is changed to 0600 when it is
  read.
- **`potato deploy` no longer uses fixed names in the host's `/tmp`.** The
  project upload and the database snapshot taken by `potato deploy pull`
  had fixed names, so another user on the host could create them first. Both
  now have random names, and both are created readable only by the deploy
  user. On a host whose login is not root, the archive `deploy pull`
  downloads was mode 644, readable by every user on the host; it is now 0600
  and owned by the login.

### Fixed

- `multirate` with `randomize_order` (or `option_randomization`) showed every
  annotator the rows in configured order. The shuffle ran over the rating
  scale, and the page then looked for rows with those names and found none,
  so it recorded the scale as the order shown. The rows are shuffled and
  recorded now; the scale keeps its order. With `display_config.num_columns`
  above 1, the items inside each row move too, so the grid reads in the
  recorded order. A `multirate` with `options_from_data` and a `select` with
  `use_predefined_labels` have no list to reorder; asking to randomise one now
  logs a warning, and no order is recorded for it.
- With `display_config.num_columns` above 1, only the first item in each
  `multirate` row was styled as an item label. The others were centred and
  not bold, on desktop and in the stacked phone layout.
- A `select` scheme with `use_predefined_labels` (`country`, `ethnicity` or
  `religion`) and no `labels` failed validation with "labels cannot be
  empty", so the documented survey examples could not load. It is accepted
  now, and an unknown list name is refused with the three valid ones.
  Setting `labels` beside it logs a warning that the page shows the
  built-in list.
- The built-in `country` list had misspelled, outdated and missing entries.
  - Six stored a misspelled value while showing the right name. They now
    store the name shown: `Afganistan` is `Afghanistan`, `Curaco` is
    `Curacao`, `Korea Sout` is `Korea South`, `Phillipines` is
    `Philippines`, `United Arab Erimates` is `United Arab Emirates` and
    `Uraguay` is `Uruguay`.
  - Two were misspelled on the page too: `Nambia` is `Namibia`, and
    `Wallis & Futana Is` is `Wallis & Futuna Is`.
  - Three used former names: `Zaire` is `Democratic Republic of the Congo`,
    `Swaziland` is `Eswatini` and `Macedonia` is `North Macedonia`. Each
    shows its former name in parentheses, and `Congo` now reads
    `Congo (Republic of the Congo)`; its value is unchanged.
  - Added: Åland Islands, Guinea-Bissau, Micronesia, South Sudan, St Martin
    (the French part; St Maarten was already listed) and Western Sahara.

  Answers saved earlier keep the old values, so map them before comparing
  with new ones. An old answer does not show as selected when its page is
  reopened.
- A `select` can take its options from a text file, one per line:
  `labels: options/languages.txt`. The code read a path there before, from the
  working directory and without a path check, but validation refused any
  string first. The file is now read when the config loads. The path is
  relative to `task_dir`, then to the config file's directory, and must stay
  inside `task_dir`. An empty file, or one that
  lists an option twice, is refused.
- The Docker image and its docs said to keep annotation output on the
  image's `/data` volume, which the path check refuses: `output_annotation_dir`
  must be inside the project. The Dockerfile comment, the entrypoint's
  read-only message and the Docker guide now say so.

- With `ai_support.holdout`, a held-out annotator's item JSON still carried
  the model's prelabels when `model_training.writeback.field` named a field
  other than `pre_annotation.field` (or there was no `pre_annotation`
  block), so they could be read in the page source. The page did not
  pre-fill them. Both fields are now removed for a held-out pair.
- Model review counted a `reject` as a label the model missed. Once the
  rejected prelabel came off the item, the item read as empty, so the reject
  left the precision denominator and entered the recall estimate. A verdict
  now records whether the item showed a prelabel when it was given; older
  rejects count against the prediction training still holds.
- A newer run whose prediction for an item was not shown (under
  `min_confidence`, empty, or rejected) left the older run's prelabel on the
  item, while model review credited the newer run with it, and the prelabel
  vanished at the next restart. The older prelabel now comes down at once.
  Prelabels that came with the data are left alone.
- A training run reported success before its predictions were written
  back, so the Training page (or a script waiting on the run) could read a
  finished run with no write-back report. The run now shows "writing back
  predictions" until that is done.
- An episode's outcome came back unselected on the timeline after
  navigating away and back, though the answer held it: the page unchecked
  every radio button before restoring the item's answers.
- Codebook merge and split re-pointed no codings: nothing linked saved
  annotations to code ids. Saves now link them per coder, merge, split and
  rename rewrite the saved labels, a split archives the source only when no
  coder still uses it, definition edits reach the Review worklist, and the
  "codebook changed" banner can show. `potato codebook --dry-run` wrote
  anyway; the CLI seeds colours and descriptions, and the server gives seeded
  codes the CLI's ids. Audit entries for rename, recolor, move and delete
  name the person. `codebook.csv` and `.qdpx` keep parents and colours.
- Snapshot manifests froze null agreement figures; they carry annotator and
  answer counts, kappa and percent agreement. A deposit reads its metadata
  from the frozen config, and a refused deposit points to `python -m potato.publish`.
  Calibration rounds record when they close.
- `annotation_ui.visibility` now sets the memo composer's default. QDPX
  exports warn when QDA or solo mode drops memos or cases. Search Claim stops
  at the per-user cap with a 409, and `qda_mode.codebook.mode` is read.
- `/admin/iaa` scores coreference, span links and events (mean pairwise F1);
  they were listed as spans with no score.
- A consensus export with an undeclared `schemes=` name is refused. The
  molecule display refuses `allow_remote`, `.fit.gz` and `.fts.gz` are read,
  ZTF light-curve columns are detections, brush masks on very large deep-zoom
  images composite at a capped resolution instead of vanishing, and a failed
  OLS4 version lookup is retried after a minute instead of stamping an empty
  version for six hours.
- The Langfuse converter reads token counts from `usage.total`, and a
  `/media/` codebook URL is checked in the media folder.

- A training run on a deep-zoom study found none of its slides: items name
  a file inside `media_directory`, and the bundle looked for it beside the
  task directory.
- A grounding scheme was offered for training, but every item came out
  with no training target, so every run had nothing to fit.
- Opening an item with a `grounding_eval` scheme saved it, so the item
  counted as done before anyone answered: the widget's blank answer carried
  its region type and was not recognised as blank. A one-item study ended
  on arrival.
- A prelabel could be saved as the annotator's answer as soon as the page
  opened: a widget wrote it back with different spacing, or with the
  label's colour filled in, and that read as an edit. A canvas that
  `grounding_eval` or `region_caption` draws on now counts as changed only
  when their own answer does.
- Two training images with the same file name in different folders could
  share one place in a run's data (one pair in 256), and the second item
  trained on the first one's image.
- A training run linked media from outside the project (an absolute path,
  `../`, or a symbolic link out of `media/`) into its data, and a remote run
  downloaded it. Such files are now left out with a warning.
- Undoing a saved drawing back to what the item arrived with was not saved,
  so the undone shape came back on reload.
- On a map, deleting every feature, suggested or stored, was not saved, and
  they came back on reload.
- Scoring detections compared every prediction with every annotated object
  at each of ten IoU thresholds. One slide with 3,000 nuclei took longer to
  score than to train on; it now takes under a second, with the same
  results.

- Items landed in different splits depending on the order
  `model_training.splits` listed `train`, `val` and `test`.
- A training run's data left out pairwise answers stored as
  `{"selection": ...}`, free-text answers, audio segments and span labels.
- `/admin/item_state/<id>` could answer `500`: it sorted `Label` objects,
  which do not compare.
- A prelabel rejected in review stayed on the item until a restart or a new
  run; it now comes down at once.
- On the Training page the "running" badge stayed after a run finished, and
  **Cancel run** and **Check** showed with no run in progress and on the
  local backend.
- A remote run waiting for its agent showed on the Training page as not
  running, with no Cancel button, and the page stopped polling it.
- If the Potato server died without running its exit handler, its ssh
  connection to a remote backend stayed open, and so did the remote agent.
- `span_link`, `coreference` and `event_annotation` answers were missing from
  every export: the export read neither store, so `links` was always empty
  in JSONL and there was no `events` key. An item whose only annotation was
  a link was left out entirely. CSV and TSV now carry them too, as
  `<scheme>._links` and `<scheme>._events` columns.
- A ranking tie (`B,D=A,C`, from `allow_ties`) was read as one item named
  `D=A`, so agreement left both tied items out of Kendall's tau and the
  Spearman footrule.
- An annotator who deleted every span prelabel on an item and moved on got
  the prediction back on returning, so "nothing here" could not be recorded.
- A slider, soft-label or pairwise-scale prelabel was saved as the
  annotator's answer when the page loaded, so the item counted as done
  before anyone touched it. It is now saved when the annotator moves on, as
  every other prelabel is.
- A `number` prelabel was never shown: it was put under the slider's input
  name, which a number box does not have.
- A `span_link` scheme's link list also listed and drew the links of every
  other link scheme on the item, such as a coreference scheme's chains.

### Changed

- The server no longer imports pandas at startup: on a clean install the
  import of `potato.flask_server` went from 0.61 s to 0.42 s.
- `install_requires` no longer lists joblib, threadpoolctl, six, soupsieve,
  pytz, python-dateutil or ujson, which no module under `potato/` imports. The first five
  still install as dependencies of pandas, scikit-learn and beautifulsoup4.

## [2.13.1] - Pairwise Order, Agreement and Export Fixes

Fixes for bugs found in 2.13.0 and earlier, and a few new settings. The
upgrade notes in the [release notes](docs/releasenotes/v2.13.1.md) list the
changes that can affect existing scripts and configs.

```bash
pip install --upgrade potato-annotation
```

### Fixed

- With `randomize_order` on a `pairwise` scheme, the page stores the letter
  of the card as the annotator saw it, so annotators who preferred the same
  response could store "A" and "B". Agreement at `/admin/iaa` and
  `/admin/api/agreement`, every export, adjudication, adaptive escalation,
  paper mode and the labeling engine read that letter as if it were the data's.
  They now apply the recorded order: "A" is the first entry of `items_key`, and
  a `scale_value` is mirrored on the scale's range.
- Several pairwise schemes on one `items_key` each permuted the list again, so
  the page showed the composition of their swaps while each scheme recorded
  only its own order. They now share one order per annotator and item.
- On a page with a pairwise scheme, `display_logic` never hid anything: the
  pairwise layout moved each form out of the container that is hidden and
  shown. It was already so in 2.12.1.
- Adaptive escalation skipped an annotator who left a question blank, so a
  species named by one reviewer and left empty by the other was not a
  disagreement; in one camera-trap review 5 of 13 disagreements were raised.
  A blank now counts as a different answer once the annotator has gone past
  the item (Previous does not count), except on free-text questions and ones `display_logic` can
  hide; a half-finished autosave is not a disagreement. The score is
  recomputed on every save and when an annotator leaves the item, and a boost
  is now withdrawn when a
  later save brings the answers back into agreement before anyone beyond the
  original cap has the item, so a corrected misclick no longer reaches the
  expert.
- Answers to survey questions hidden by `display_logic` were stored when a
  request answered them anyway. They are dropped when the page is left.
- Span agreement (token kappa and positional alpha at `/admin/iaa`, and the
  span rows of the reliability export) kept only the longest of overlapping
  spans, so a coder who applied two overlapping codes agreed perfectly with
  one who applied only the longer. A position now carries every code that
  covers it.
- STAPLE was implemented and documented and called by nothing. The volume
  agreement report at `/admin/iaa` now runs it on items with three or more
  annotators and gives each annotator's sensitivity and specificity per label
  in the JSON report. For image masks it is still a Python call, and the docs
  now say so.
- With a crowd provider, a participant screened out by `exit_when` (or failing
  training) saw "You have completed the annotation task and your responses
  are saved" beside the screen-out code, and the rule's `message` was never
  shown. The done page now shows the message instead.
- A Qualtrics survey whose screener can end it before the randomizer
  imported with `balance_on: assigned`, so people turned away at the screener
  counted toward a cell. The importer writes `balance_on: completed` then and
  says so in the warnings.
- `/admin/iaa` skipped `rubric_eval`; it is scored per criterion like
  `multirate`. The `reliability` export skipped `pairwise`; a binary scheme
  gets a nominal row and a scale scheme an interval one, in data order.
- A polygon drawn on a volume segmentation was saved only as a shape, so it
  was missing from the NIfTI and DICOM SEG masks and from 3D Dice. A closed
  polygon now paints its region into the label's mask on that slice; boxes
  stay shapes in `__shapes.json`.
- `potato validate` said `pre_annotation` was planned for removal in 3.0, so
  every imported project (camera traps, BirdNET, QDPX, ...) was flagged. It is
  not deprecated: the labeling engine's `static` source accepts labels where a
  contract certifies them and does not prefill an editable starting point.
- A config with no annotation schemes passed `validate --strict` and then
  crashed the server at startup, and leaving `annotation` out of
  `phases.order` did not skip it: the phase ran after the last page listed,
  after any debrief. `potato validate` now reports both as errors, with a note
  on how to run a study with nothing to annotate (one item with a one-label
  radio; a `pure_display` item never completes).
- The export command read only JSON data files, so a project whose
  `data_files` are CSV or TSV exported with "Loaded 0 items" and every
  exporter that needs the item text lost it. CSV, TSV and parquet are read
  with the server's parser. A `.CSV` data file (Excel on Windows writes the
  extension in capitals) was refused at boot; extensions are compared
  case-insensitively.
- A cuboid's class could not be changed in the point-cloud viewer: the class
  buttons and keys set only the class of the next object. With an object the
  annotator selected they relabel it, and in a sequence the whole track. A
  detector's or an import's box that is moved, turned or resized is marked
  `edited`, as relabeling and attribute changes already marked it.
- KITTI exports clipped 2D boxes at the image width and height (1224, 370)
  instead of the last pixel (1223, 369), wrote tracking labels with two
  decimals where KITTI has six (an unchanged box came back at 3D IoU 0.979),
  and wrote `-0.00`. An imported box's own truncation was raised by the share
  measured from its corners; it is now written as imported unless someone
  edited the box. The `kitti_tracking` importer marks occlusion and truncation
  `per_keyframe`, so an edit on one frame no longer changes the whole track.
  A point-cloud import names its scheme `objects`, not `image_annotation`, and
  the `kitti_3d` export counts items rather than (annotator, item) records.
- A `text_edit` line left unchanged saved nothing on Next, so the progress
  counter did not move and an export could not tell a line someone checked
  from one nobody opened. Next now saves it as accepted, with edit distance 0.
- `balance_on: completed` counted only finished participants, so everyone who
  started together counted toward no cell: 12 readers arriving at once split
  8 and 4 across two lists. Participants still in progress now count until
  `conditions.in_progress_minutes` (default 60) after their assignment or last
  activity; after that they are treated as dropouts and replaced.
- The PCIbex importer dropped a comprehension question shown after a
  `DashedSentence` (`newText(row.Question)` answered with `newKey`) and did
  not list it in `IMPORT_REPORT.md`. It is imported as the trial's question,
  answered with the template's keys, and the report says which.
- The `codebook` export counted 0 uses for every `hierarchical_multiselect`
  code, reading the stored `selected_labels` as a code name.
- The self-paced reading hint said "Space = next word" when the regions were
  phrases. It says "region" unless every region is one word.
- On a spectrogram covered by BirdNET's full-band boxes, a drag meant to
  draw a missed call moved a detection instead, since a press on a box always
  started a move. A detector's box that is not selected is now drawn over; a
  click selects it, and a selected box moves as before.
- The QDPX export failed the REFI-QDA XSD when a source had both highlighted
  passages and whole-source codes, because the source's own codings were
  interleaved with the selections. Those codings also had no `creatingUser`,
  and a `hierarchical_multiselect` answer became one code named
  `selected_labels`.
- A `hierarchical_multiselect` built from a `taxonomy`, `taxonomy_file` or
  `taxonomy_preset` had no codes in the `codebook` and `qdpx` exports, which
  read `labels`. `taxonomy_file` was also never loaded by the export command.
- QDPX import put code definitions under `description`, which the span page
  does not show; they are also the label's `tooltip` now. Codes on a whole
  source became an unused `document_codes` field; they are a `document_codes`
  multiselect question. Each imported span keeps its coder as `annotator`. A
  label's `parent`, which carries the imported code tree, was ignored by the
  `codebook` and `qdpx` exports of a flat scheme and is now read.
- An image box could not be relabeled: a label button set only the label of
  the next box drawn. With a box selected, a label button or number key now
  relabels it, and a detector's box relabeled this way is marked `edited`. A
  box just drawn also could not be selected by clicking it until something
  redrew the canvas. `Escape` deselects, and polygon points are clamped to the
  image as box corners are, so a point in the margin no longer saves a
  negative coordinate.
- Camtrap DP exports pointed at the 1.0 profile, which frictionless 5.17 and
  later cannot resolve; they use 1.0.2. A package of single images gets
  `gbifIngestion: {observationLevel: media}`, without which GBIF's converter
  found 0 occurrences. `--option media_license=` adds the media license the
  profile requires once a license is listed, and the export warns when only
  `license` is given.
- Darwin Core `associatedMedia` held the Potato server's own `/media/` path.
  It is an http(s) URL, or the file under `--option media_base_url=`, or empty
  with a warning.
- The MegaDetector importer ignored `latitude` and `longitude` on image
  entries, so deployments had no coordinates and Camtrap DP `spatial` stayed
  empty. A `file` that is an http(s) URL is now the image URL, rather than a
  path under `/media/`.
- BirdNET 2.4's `nocall` rows imported as boxes and as a label. They are left
  out and counted, and a recording with only a `nocall` row stays an item with
  no boxes, as an empty Raven table does.
- The import summary counted items with suggestions as "model suggestions":
  "4 model suggestion(s)" for 621 boxes. It counts the boxes and labels, and
  names the items they are on.
- A Qualtrics slider with one statement had the statement appended to its
  question ("...watching news: Minutes per day").
- The runtime (jsPsych, OSWeb) CSV exports wrote Python `True`/`False`; they
  write `true`/`false`, as jsPsych does.
- The `dicom_seg` warning about volumes that are not DICOM counted each
  annotator's copy of an item: "9 item(s)" for 3.
- `/admin/iaa` printed a count broken down by label, such as
  `n_pairs_by_label`, as a measurement ("9.000").
- The admin login page said the generated key is in the server log at
  startup. It is written to `admin_api_key.txt` the first time an admin page
  is opened, and the log names the file, not the key.
- Adaptive escalation compared pairwise answers by the label name
  (`selection`), so every pair of annotators agreed and no pairwise item was
  escalated.
- A randomized pairwise page still carried the item in data order in its
  `[data-instance-json]` record, beside the shuffled candidates, so the
  original order could be read off the page. The page and both instance-data
  APIs now get one annotator view of the item, with the candidates in the order
  shown. The page's item data also kept machine labels and held-out
  pre-annotations that the APIs already removed; they are removed there too.
- The configuration guide showed `item_properties.context_key`, which nothing
  reads. It is removed from the example.
- The `coding_eval` `preference` export looked for a `label` key that
  pairwise never writes and produced no rows. It reads `selection` and writes
  the chosen and rejected responses.
- Span agreement at `/admin/iaa` was always empty. Every span measure read
  n/a over 0 items, however many annotators had marked spans, because the
  report expected saved spans grouped by scheme and they are stored one entry
  per span. The report now reads them as stored.
- The agreement badges on `/admin/iaa` and the dashboard called anything
  from 0.6 up *strong*, beside a legend that calls 0.6 to 0.8 *substantial*.
  They now use the legend's words: *substantial* from 0.6 to 0.8, *strong*
  above 0.8 and *poor* below 0.2, and the dashboard's badges follow
  `ui_language`. The JSON `band` field can now be `substantial`. The
  `ui_language` key `iaa_band_weak` is gone; *poor* comes from
  `iaa_band_poor`.
- `/admin/api/agreement` compared multiselect answers as whole sets, so
  {neutrophil, T cell} against {neutrophil} was complete disagreement and the
  kappas could come out negative for annotators who mostly agreed. Multi-label
  schemas now report Krippendorff's alpha with MASI distance and mean Jaccard,
  as `/admin/iaa` does, with `"metric_type": "masi"` and no kappas.
- A survey question marked `required: true` was enforced only in the browser.
  A plain POST to `/consent` or `/prestudy` left it unanswered and moved on, so
  an `exit_when` screen-out on that question never ran. The server now holds
  the participant on the page, as it already did for `required_label`; a
  question hidden by its `display_logic` is not required.
- `docs/workflow/surveyflow.md` showed survey questions in the 1.x format
  (`text`, `schema`, `choices`, `right_label`), which the server refuses at
  boot, a `language` list that does not exist, and a phase `header` key that
  nothing reads. The examples now use the scheme format, and the legacy
  section says `surveyflow` is no longer read.
- The media proxy (`/api/audio/proxy`) and waveform downloads connected to
  the validated IP with no TLS server name and with certificate checks off.
  A host that needs SNI, such as the one serving the tiered-annotation
  example's audio, failed the handshake and the proxy returned 502, and a
  server presenting any certificate was accepted. Pinned fetches now send the
  hostname and verify the certificate against it. A URL with a literal IP
  address now needs a certificate that names that IP, as a browser would.
- `video_annotation` read nothing from `tracking_options`: interpolation was
  always linear and the documented auto-advance never ran. Both now work;
  `auto_advance_frames` defaults to 0, and an unknown key or interpolation is
  refused at boot.
- Conjoint profiles shown without a `profiles_field` were picked from the
  length of the item id and attribute names, so they were not random and were
  not saved. The server now draws them, seeded per annotator and item, and
  records them in the behavioral data with the choice.
- TextGrid and EAF exports wrote the first annotator only. With several, each
  annotator gets a file (`<item>_<user>_<schema>.TextGrid`).
- TextGrid text doubled every backslash on each round trip and escaped quotes
  with a backslash, which Praat does not read; quotes are now doubled. `xmax`
  is the length of the recording rather than the end of the last label.
- EAF exports dropped parent links (`REF_ANNOTATION` with no
  `ANNOTATION_REF`), wrote time-aligned dependent tiers as symbolic, mapped
  `Symbolic_Association` to `Included_In`, left out `PARTICIPANT` and some
  linguistic types, and wrote the Potato server path as `MEDIA_URL`. Imports
  now keep parents, constraints, participants and linguistic types, and
  exports write all four. `MEDIA_URL` is a `file://` URL (an `http` URL is kept
  as given), with `./<file>` in `RELATIVE_MEDIA_URL`.
- `interlinear_gloss` had no agreement at `/admin/iaa`, and
  `/admin/api/agreement` reduced it to the scheme name, so any two annotators
  agreed perfectly. `/admin/iaa` now scores segmentation, gloss, per-morpheme
  gloss and each extra tier, with alpha and percent agreement per word.
- Camtrap DP and Darwin Core wrote every reviewer's boxes, so two reviewers of
  one animal published two observations, and `--option annotator=` was
  ignored. They now write one reviewer per item, as the MegaDetector export
  does, and warn when an item had several.
- The Raven export kept the detector's `Confidence` on boxes a reviewer
  resized or drew. Those boxes now get 1.0, as in the MegaDetector export, and
  a `Box Source` column (`ai`, `ai (edited)`, `human`) records where each box
  came from. Imported again, the column is kept as an attribute of the box.
- On radio and multiselect, a second label with the same `key_value` was
  left off the page. It is now shown without a shortcut, with a warning.
- Span labels' `key_value` did nothing unless the scheme also used sequential
  keys, and no span shortcut reached the page's key handler. Both work now.
  `abbreviation`, read and then unused, is now the text of the chip over a
  span.
- A dict label broke the HuggingFace dataset card, appeared as a Python dict
  in the AI chat system prompt, and could become the whole dict in a
  `highlight` label suggestion. `confidence` wrote "Level N" padding into the
  config's own label list.
- In the tiered annotation editor, a segment dragged in the waveform while
  paused stayed at its old place in the zoomed timeline until playback.

### Added

- **`assignment_hold_minutes`**: when an annotator runs out of work, items
  other annotators hold but have not reached move to them instead of being
  shared, and an item the holder has been shown stays theirs while they have
  been active within that many minutes (after that it moves too). An
  annotator whose remaining items are all held is told so and stays in the
  study instead of being finished. Without it, an `overlap_sample` study
  with `fixed_order` double-coded 41 items where it asked for 15. Off by
  default.
- **`batch_assignment.randomize_within_list`**: each participant gets their
  list's items in their own order, seeded per participant, where everyone on a
  list used to see the file order.
- **`item_properties.private_keys`**: item fields the annotator's browser never
  receives, for keeping a comparison blind (the model behind each response,
  say). They are kept in exports.
- **Point tiers** in `tiered_annotation` (`point: true`): click to place a
  mark, drag to move it. TextGrid point tiers (`TextTier`) import as point
  tiers and export as `TextTier`, so ToBI tones and breaks round-trip.
- **Span rows in the reliability export.** Span schemes get positional alpha
  over characters, with the bootstrap interval, like the other schemes.

### Changed

- `krippendorff_alpha_u` is now `positional_alpha`, in the `/admin/iaa`
  report and in `potato.server_utils.iaa.span`. It was nominal alpha over
  per-character labels, never Krippendorff's unitizing alpha, and the old name
  said otherwise. Scripts that read the old key need the new one.
- Config keys that are accepted but read by nothing now warn at boot, so
  `validate --strict` fails on them: `surveyflow`, `automatic_assignment`,
  top-level `prestudy`, and `active_learning.annotation_routing`,
  `routing_thresholds` and `verification_sample_rate`. Each warning says what
  to use instead. Six examples that set them no longer do.
- `validate` checks the keys inside dict labels against what each type reads,
  and `--strict` fails on the rest; `key_binding` is pointed at `key_value`.
  The per-type list is in the [config reference](docs/configuration/config_reference.md).
  Dict labels on `text`, `multirate`, `pairwise` and `pure_display`, which
  rendered as a Python dict or raised, are refused. Six examples used
  `key_binding`; they now use `key_value`, so their shortcuts work.
- `--strict` accepts the flat `active_learning` keys the docs use
  (`classifier_name`, `vectorizer_name` and the rest).
- The `.qdpx` importer names every picture, PDF, audio and video source it
  skips, not only when a project has no text, and the exporter warns that
  memos and cases are not included.

## [2.13.0] - Science Viewers, Scheduled Sessions and Consensus

This release adds viewers and formats for signals, chemistry, spectra,
microscopy, astronomy and clinical imaging; ontology-backed labels; math
rendering; consensus aggregation across annotators; and scheduled sessions
with reminders, experience sampling and Delphi rounds. 80 annotation types
(76 in 2.12.3), 31 display types (27) and 71 export formats (60).

```bash
pip install --upgrade potato-annotation
```

### Science viewers

- **Time series.** New `time_series` display (uPlot) and `interval_label`
  scheme for multi-channel signals. Brush intervals, click events, or label
  fixed epochs with keys; the server sends decimated windows only. Readers
  for EDF/EDF+/BDF, WFDB (`signals` extra), CSV/Parquet and BIDS
  `events.tsv`; exports `interval_label` (CSV/JSONL) and `bids_events`.
  `signal_field` must name a `time_series` field, checked at startup.
- **Chemical structures.** New `chemical_structure` scheme (OpenChemLib
  editor; molfile V3000, canonical SMILES, InChIKey with
  `potato vendor fetch rdkit`) and `molecule` display with atom selection for
  `viewer_selection`. Answer keys (exact, ignore-stereo, substructure) are
  graded server-side with the optional `chemistry` extra. New `chemistry`
  export (CSV, SD file, selected atoms).
- **Spectra.** New `spectrum` display (Plotly) and `peak_picking` scheme for
  NMR, IR and MS: click to pick peaks, drag to integrate, accept or reject
  suggested peaks. JCAMP-DX and CSV are read natively, and mzML with the
  `spectra` extra. New `peak_table` export writes one row per peak, region
  and rejected suggestion.
- **Multichannel microscopy.** New `microscopy` scheme for OME-Zarr and
  OME-TIFF images (`microscopy` extra): channel toggles, colours and contrast,
  z and t, the file's resolution pyramid, regions with classes, and cell
  classification from a label image. Tiles are composited on the server, so
  the viewer needs no WebGL. The `microscopy` export writes QuPath-readable GeoJSON,
  a cell CSV and OME-Zarr label images.
- **Astronomy.** New `fits_cutout` display. FITS images are cut out and
  scaled on the server (`astro` extra) and shown alone or as a
  science/reference/difference triplet with shared zoom and crosshair, an
  RA/Dec readout, and an optional light curve. Includes a transient-vetting
  example with a Galaxy-Zoo-style host question tree.
- **Clinical formats.** `volume_annotation` exports a DICOM SR (TID 1500)
  with each segment's volume and the annotator as observer (`dicom_sr`), and
  SEG segments carry per-label SNOMED/DCM codes from a `dicom:` key.
  Whole-slide regions import from and export to QuPath GeoJSON and ASAP XML
  in level-0 slide pixels (`qupath_geojson`, `asap_xml`).

### Labels, math and aggregation

- **Ontology-backed labels.** `label_source` on radio, multiselect, span and
  image_annotation schemes adds a term search box. Terms come from a local
  OBO 1.4 file or, with `allow_network: true`, from an OLS4 server through
  Potato. Each pick stores `{obo_id, label, iri, ontology_version}`,
  agreement compares `obo_id`, and `--format ontology_terms` exports one row
  per term.
- **Math rendering.** A top-level `math: {enabled: true}` block renders
  `$…$`, `$$…$$`, `\(…\)` and `\[…\]` with a vendored copy of KaTeX 0.18.11
  in item text, display fields, process_reward and trajectory_eval steps, and
  cloze passages. Span targets keep the LaTeX source. Cloze gains
  `scoring: numeric` (with `tolerance`) and `scoring: latex`.
- **Consensus aggregation.** New `consensus` export: per-answer vote counts
  and fractions with a retired/needs_review flag, DBSCAN clusters of image
  points (pixel or image-fraction eps), and median consensus boxes grouped by
  IoU, written as CSV and JSON. It is configured with a
  `consensus_aggregation` block. Zooniverse imports now record each image's
  size so imported drawings aggregate in pixels.

### Scheduled sessions

- A `schedule:` block for follow-up waves with windows, experience-sampling
  prompts (random or fixed times, expiry, compliance and latency) and Delphi
  rounds with controlled feedback and stopping criteria. A `notifications:`
  block adds reminders by email (SMTP), SMS (Twilio) or Prolific message,
  with credentials read from environment variables, consent-gated contact
  details kept out of every export, signed resume links, an admin page at
  `/admin/schedule` and a `schedule` export.

### Fixed

- `image_annotation`: shapes moved together after a rubber-band selection
  were saved relative to the selection's centre instead of the image, so they
  reloaded in the wrong place. A box drawn across an existing shape, such as a
  region from `potato import`, was saved the same way, because the
  rubber-band selection also ran while a drawing tool was armed. It now runs
  only in select mode.
- `potato import` prints `potato start` as the command to run the project it
  wrote, and the generated README says the same.

### Dependencies

- New install extras: `signals` (wfdb, pyarrow), `chemistry` (rdkit),
  `spectra` (pyteomics, psims, lxml), `microscopy` (zarr, tifffile), `astro`
  (astropy). Vendored browser libraries: uPlot 1.6.32, OpenChemLib 9.25.0,
  KaTeX 0.18.11. RDKit.js 2026.3.6 is fetched with `potato vendor fetch
  rdkit`. See [Third-party components](docs/deployment/third_party_licenses.md).

## [2.12.3] - Clean Rebuild of 2.12.2

2.12.3 has the same code as 2.12.2. The 2.12.2 wheel and source package on
PyPI were built from a working copy that also held unreleased, unfinished
features, so they do not match the v2.12.2 tag. 2.12.3 is built from its tag.
If you installed 2.12.2 from PyPI, upgrade. The 2.12.2 Docker image was built
from the tag and is not affected.

```bash
pip install --upgrade potato-annotation
```

For what changed since 2.12.1, see the [2.12.2 release notes](docs/releasenotes/v2.12.2.md).

## [2.12.2] - Security Fixes, Per-Annotator Chats and Paradata Phases

This release fixes a stored cross-site scripting bug present in every 2.x
release and escapes untrusted values on the admin, adjudication and
several display pages. It also stores agent chats per annotator, fixes image
export sizes, landmark drift and the deep-zoom layout, and adds a `phases`
key for the paradata trackers. Upgrade every running study.

```bash
pip install --upgrade potato-annotation
```

### Security

- **Item data could run script on the annotation page.** Every item's
  fields are written into the page as JSON inside a `<script>` element.
  An item whose text contained a closing script tag ended that element
  early, and whatever followed ran in each annotator's browser. The HTML
  sanitizer did not see this path. The JSON is now written with `<`, `>` and
  `&` escaped. Every release from 2.0.0rc2 on is affected.
- **Untrusted values are escaped on the admin and adjudication pages.**
  Usernames, crowd participant IDs from URL parameters, annotators' free
  text and item text were inserted into the admin dashboard and the
  adjudication forms without escaping. The admin page also holds the admin
  API key, so script there could read it. The Questions tab now shows each
  scheme's name and description as text.
- **More pages escape item, annotator and model text:** the code, PDF,
  spreadsheet, document and protein displays; the embedding view, corpus
  map, entity linking, multi-document events, codebook and search; the solo
  mode, psychometrics, truth-serum, boundary and think-aloud dashboards; the
  web-agent and live-agent viewers; and the extractive QA restore.
- **The HTML sanitizer refuses `java<TAB>script:` links.** A tab, line feed
  or carriage return inside the scheme got past the link check on sanitized
  instance text.
- **The web-agent proxy and SVG media are sandboxed.** Pages fetched through
  the web-agent proxy, and SVG files served through `/media/proxy`, now get a
  sandboxing Content-Security-Policy, so they cannot run script on Potato's
  origin. Proxied pages load their resources with a signed, proxy-only token
  that expires after 12 hours.
- **MTurk's submit address must be an MTurk host.** `turkSubmitTo` comes from
  a URL parameter and becomes the done page's form action. Only
  `https://www.mturk.com` and `https://workersandbox.mturk.com` are accepted
  now; any other value shows no submit form.

### Agent chat storage

Finishing an `interactive_chat` conversation wrote it into the item that
every annotator shares. A second annotator on that item saw the first
annotator's conversation in place of their own chat panel, and the
conversation was lost on restart and missing from exports. Conversations
are now stored per annotator and item in `<task_dir>/project.sqlite`. They
survive a restart and are exported: JSONL records carry an `agent_chat`
object, and CSV and TSV exports write an `agent_chat_turns` file with one row
per turn. See [Interactive chat](docs/agent-evaluation/interactive_chat.md).

### New features

- **Paradata trackers can be limited to some phases.** `authenticity`,
  `keystroke_logging`, `annotation_telemetry` and `interaction_tracking`
  accept `phases`, a list of phase types or `phases.order` names. Outside
  these phases the script is not loaded and the server drops its posts, so
  a study can start recording only after consent. Without the key nothing
  changes. The recording notice stays on every page. Outside its phases,
  `interaction_tracking` keeps only the timing events of items, as with
  `enabled: false`, and nothing from consent and survey pages. A post for
  an annotator's item that arrives after they left annotation (the final
  flush of the last item) still counts as annotation. An unknown phase is a
  startup error. With `phases` that leave out annotation, the admin panel
  does not count the missing data against annotators.
  ([#177](https://github.com/davidjurgens/potato/issues/177),
  [#178](https://github.com/davidjurgens/potato/pull/178), by @Eyecatch3r)
- **jsPsych pages can report answers to page rules.** `answers: [agree]` on
  a `type: jspsych` page takes `agree` from the last trial that recorded it,
  as a survey question or a data field, and makes it `<page>_agree`, which
  `show_when` and `exit_when` can test. A consent page written in jsPsych can
  now screen out a participant who declines. Before, its `exit_when` had
  nothing from the run to test
  ([#177](https://github.com/davidjurgens/potato/issues/177)).

### Bug fixes

- **Image exports used another image's size.** The Cityscapes, CVAT, Darwin,
  KITTI, DAVIS, MOT and LabelMe exports sized every image from the record of
  the image annotated last whenever an image's size came only from its own
  mask. Coordinates were then scaled to the wrong frame.
- **Landmarks drifted on every save.** A landmark's stored point moved right
  by about half its label's width each time it was saved and restored, and a
  new landmark was drawn a few pixels from the click.
- **Deep-zoom slides were squashed and cut off.** The drawing canvas kept a
  fallback height that differed from the slide viewer's, so the slide was
  squashed vertically and shapes drew below the tissue they outline. The home
  view also fitted the slide's width and cut off its bottom. It now fits the
  whole slide and re-fits on resize until the annotator zooms or pans.
- **Malformed interaction batches changed saved data.** A
  `/api/track_interactions` batch with a bad entry could record part of the
  batch and then fail with a server error. The whole batch is now checked
  first, and a bad one gets a 400 before anything is recorded.
  Scroll depth is kept between 0 and 100
  ([#179](https://github.com/davidjurgens/potato/pull/179), by
  @abaichuan1017).
- **Batch participants saw the whole pool in their progress count.** With
  `batch_assignment`, the counter included items from other groups. It now
  counts only items the participant can be given
  ([#180](https://github.com/davidjurgens/potato/pull/180), by
  @abaichuan1017).
- **A participant stuck in the login phase could not get back in.** A saved
  state left at the login phase sent the participant round a redirect loop.
  Signing in now moves it on to the first configured page
  ([#181](https://github.com/davidjurgens/potato/pull/181), by
  @abaichuan1017).
- **Autosave loaded active learning when it was off.** The first save
  imported the active-learning module and scikit-learn even when
  `active_learning` was absent or disabled
  ([#182](https://github.com/davidjurgens/potato/pull/182), by
  @abaichuan1017).
- **`potato validate` names `base_html_template`.** The key was documented
  as the base template of every page, but nothing reads it: every page
  renders through `base_template_v2.html`. Its description now says so, and
  `potato validate` warns about it the way it warns about `header_file`.
  The authenticity and keystroke examples no longer set either key.
- **The `runtime` export's description** named runtimes Potato does not have.
  It now lists jsPsych, the headphone check and external tasks.

## [2.12.1] - Display Logic, Export and Listening-Test Fixes

Fixes for bugs found in 2.12.0 after it was published, and two corrections
to its release notes.

```bash
pip install --upgrade potato-annotation
```

### Bug fixes

- **Unticking a checkbox updates display logic.** The page updated
  display logic when a box was ticked but not when one was unticked, so a
  question gated by `count_gt 1` stayed on screen after the boxes were
  cleared, and one gated by `count_equals 0` did not come back. This dates
  from before 2.12.0.
- **Survey-only studies export their answers.** With no item annotations,
  the CSV and TSV exports refused to run unless the study also used
  conditions, page rules, a runtime page or `trial_timing`, and JSONL always
  refused. With `export_include_phase_data: true` they now write the survey answers (CSV
  and TSV also write authenticity, participants and trials); without it, the
  error message names that key. JSONL no longer writes an empty
  `annotations.jsonl`.
- **Listening-test anchors need a WAV reference.** A `mushra` scheme with
  `anchors` and a FLAC or MP3 reference passed validation, and the anchor
  clips then returned HTTP 500. The server now refuses to start and names
  the item. `potato validate` does not load items, so it does not catch
  this, as with the other per-item listening-test checks.
- **The reliability export no longer logs a warning per resample.** On a
  small study, every bootstrap resample with no variation logged a
  `float division by zero` warning,
  about 300 lines at the default 1000 resamples on three items. The count is
  now given once, in the export's warnings and in `reliability.md`.
- **An MOT export that writes nothing fails.** When every sequence was
  skipped (a remote video whose size is unknown, say), the export reported
  success. It now fails with "Nothing was written." and the reasons.
- **`potato deploy --hf-oauth --dry-run` no longer warns that sign-in is
  open.** `--hf-oauth` replaces the sign-in page with Sign in with Hugging
  Face, and the preflight check `D003` now knows that.
- **The documentation site builds.** A link in the listening-tests page
  pointed at a page that had moved, which failed the strict docs build.

### Corrections to the 2.12.0 notes

- **`equals` on a multiselect.** The 2.12.0 notes said `equals` no longer
  matches a single selected option in the browser. It does, in the browser
  and on the server. What changed is that with two or more options ticked,
  `equals` is false in both; the browser used to compare the options'
  comma-joined text, so `equals: "a,b"` matched. Use `contains` to test
  whether an option is ticked.
- **Survey-only export.** The 2.12.0 notes said the CSV and TSV exports
  write phase answers for a study with no item annotations. In 2.12.0 that
  held only for studies that also used experiment-flow features; the first
  bug fix above makes it hold for any study with
  `export_include_phase_data: true`.

## [2.12.0] - Experiments, Survey Import and Formats from Other Fields

This release adds runtime phases (jsPsych timelines, a headphone check and
external tasks as pages of a study), experiment flow (conditions, page
skipping, screen-outs, counterbalancing), timed trials, self-paced reading
and listening tests; survey import from seven tools; and annotation types and
formats for survey experiments, content analysis, ego networks, cultural
domain analysis, incentivized elicitation, interlinear glossing, digital
humanities, camera traps, bioacoustics, maps, protein structures and genome
loci. 76 annotation types (61 in 2.11.1), 27 display types (24), 60 export
formats (32) and 38 import formats (20) plus seven survey formats.

```bash
pip install --upgrade potato-annotation
```

### Runtime phases and experiments

- **Runtime phases.** A phase page can run a task instead of questions:
  `type: jspsych` (a jsPsych 8.3.0 timeline; jsPsych and 15 plugins ship with
  Potato, and `extensions: [mouse-tracking]` loads the mouse-tracking
  extension 1.2.0), `type: headphone_check` and `type: external`. Every
  runtime phase takes `show_when`, `exit_when` and counterbalancing, runs
  under a Content-Security-Policy that allows requests only to the Potato
  server, cannot be skipped, and stores its runs in `project.sqlite` (table
  `runtime_runs`). Shared keys: `extra_scripts`, `assets_dir`,
  `expose_answers`, `save`, `allow_rerun`, `max_data_mb`,
  `csp.extra_sources`. `--format runtime` exports runs, trials, interaction
  events and raw data for every runtime; `--format jspsych` for jsPsych pages
  only. The WebGazer extension is not shipped (it needs `'unsafe-eval'`).
- **Headphone check.** `test: huggins | antiphase | both`, `trials`
  (default 6), `pass_threshold` (default 5), `on_fail: screen_out`
  (default) or `continue`. The server makes the sounds, picks each trial's
  target, serves each trial's three sounds as one WAV from
  `/runtime/<page>/stimulus/<n>.wav`, and scores responses against its own
  record; posted `target`, `correct` or `scored` values, repeat answers and
  answers to sounds never fetched are ignored. The page answers
  `<page>_passed` and `<page>_correct`.
- **External tasks.** `url` with `{participant}`, `{return_url}`, `{run_id}`
  and `{condition.<factor>}` placeholders, `return_params`, `description`,
  `button_text`, `new_tab`. With `return_secret` (16+ characters) the return
  must carry `sig`, an HMAC-SHA256 over the run id and the percent-encoded
  returned parameters sorted by name; a missing or wrong `sig` gets 409 and
  leaves the page unfinished. `url` must be `https://`, or `http` only for
  `localhost`, `127.0.0.1` or `[::1]`.
- **Conditions.** `conditions.factors` with `assignment` (`balanced`,
  `random`, `round_robin`), `balance_on` (`assigned`, `completed`),
  `max_per_cell` and weighted `cells`; `condition.<factor>` in
  `display_logic`, `show_when` and `exit_when`;
  `batch_assignment.group_by_condition` gives each cell its own items.
- **Wording per condition.** `{condition.<factor>}` in item text, question
  wording or option labels is replaced, HTML-escaped, by the participant's
  level, on both page-render paths and in `/api/current_instance`,
  `/api/instance_data` and `/api/spans/<id>`; span offsets count the filled
  text. `data-condition-only="factor=level"` removes an element for everyone
  outside that level. Exports write the raw item text.
- **Page rules and order.** `show_when` skips a phase page; `exit_when`
  screens a participant out with `message` or the crowdsourcing platform's
  screen-out outcome, and a screened-out participant cannot go back.
  `phases.counterbalance` (`random` or a Williams `latin_square`, balanced
  within each condition cell) and `randomize_questions` (`pin_first`,
  `pin_last`). Everything is recorded in `flow_record`; `potato validate`
  checks page rules against the phase files.
- **Nested display logic.** `all`, `any` and `not` groups, up to 8 levels,
  in `display_logic`, page `show_when` and `exit_when`, evaluated the same way
  in Python and the browser. New operators `count_gt`, `count_lt` and
  `count_equals`. Validation errors give a path such as `show_when[1].any[0]`.
- **Timed trials.** `trial_timing`: fixation, stimulus duration, deadline,
  ITI and key-to-label RT from the frame the stimulus appeared, with
  server-side plausibility flags. A timeout finishes the item for the
  participant without counting toward the item's quota and is not graded as
  an attention-check failure.
- **Self-paced reading and maze.** `trial_timing.presentation` with `mode`
  `moving_window`, `centered`, `cumulative` or `maze` (`field`,
  `region_separator`, `advance_key`, `question_field`, `distractor_field`,
  `maze_keys`, `on_error`, `mask_char`). Regions are recorded per trial with
  a new `completed` outcome, and the CSV/TSV exports add `regions.<fmt>`.
  Examples: `examples/advanced/self-paced-reading/`,
  `examples/advanced/maze-task/`.
- **Listening tests.** `annotation_type: listening_test` with `method`
  `mushra` (default), `bs1116`, `acr`, `dcr`, `ccr`, `abx` or `p835`. The page
  gets slot names and opaque audio URLs from `/api/listening/plan` and
  `/api/listening/audio/...`; the stimulus, reference and condition fields
  are not sent to the page, `/media/` refuses the stimulus files, and WAV,
  FLAC and MP3 responses carry random padding. MUSHRA low-pass `anchors` are
  generated from PCM WAV references. `--format listening_test` writes
  ratings, a per-condition summary, ABX tests and MUSHRA post-screening. No
  P.808 clips or ITU texts are bundled. Examples:
  `examples/audio/listening-test-mushra/`,
  `examples/audio/listening-test-p808/`.
- **Cloze** (`annotation_type: cloze`): fixed `text` or per-item
  `source_field`/`answer_field` passages; the answer key is not sent to the
  browser, and the CSV/TSV export scores each blank (`scoring`:
  `case_insensitive`, `exact`, `normalized`).
- **LexTALE.** `lextale: {answer_field, word, nonword}` on a radio scheme;
  the answer field is kept off the page, and `--format lextale` writes
  `lextale.csv` per participant. The item lists are not bundled.
- **Ibex and PCIbex import** (`-f ibex`): SPR, maze, rating and key trials,
  with Latin-square lists as a `list` condition and one data file per list;
  `IMPORT_REPORT.md` lists what was not translated. A missing stimulus column
  or zero items is an error and writes nothing.
- The CSV/TSV exports write `participants.<fmt>` and `trials.<fmt>`, also
  for a study with no item labels.

### Survey import and survey experiments

- **Survey import.** `potato import` reads Qualtrics (`qualtrics`, `.qsf`),
  SurveyJS (`surveyjs`), LimeSurvey (`limesurvey`, `.lss`), XLSForm
  (`xlsform`), REDCap data dictionaries (`redcap`), Beiwe (`beiwe`) and
  Network Canvas (`network_canvas`) into survey pages, with the source's
  logic as nested `display_logic`, page `show_when` and `exit_when`.
  Qualtrics randomizers become `phases.counterbalance` or a `conditions`
  factor. `-o DIR` writes a new project; `--into CONFIG` writes a merged copy
  (`<config>.with-<source>.yaml`) and never changes the original; also
  `--survey-slot`, `--survey-language`, `--prefix`. `IMPORT_REPORT.md` lists
  what was not carried over; a rule that translates only in part is left out
  so the question stays visible. See *Survey Import*.
- **List experiments and randomized response.** `list_experiment` (`items`,
  `sensitive_item`, `treatment: {factor, level}`; the control group's page
  does not contain the sensitive item) and `randomized_response`
  (`method: forced_response | crosswise`). `--format survey_experiments`
  writes `survey_experiments.csv` with estimates, standard errors and 95%
  intervals. Example: `examples/advanced/sensitive-questions/`.
- **`taxonomy_file`** on `hierarchical_multiselect`: a CSV (`code`, `label`,
  `parent`, optional `description`), JSON or YAML codebook; `show_codes`
  shows codes beside labels. Duplicate codes, unknown parents, loops and
  repeated labels (unless `show_codes` separates them) are refused. The CAP
  codebook and Manifesto data are not bundled.
- **`reliability` export.** Krippendorff's alpha per scheme with a bootstrap
  interval (`--option bootstrap=N`, `--option seed`), percent agreement, and
  the level of measurement (nominal, ordinal, interval, MASI). Example:
  `examples/classification/codebook-content-analysis/`.

### Networks, cultural domains and incentives

- **Ego networks** (`ego_network`): `stages` of `name_generator`,
  `name_interpreter`, `dyad_census` and `sociogram`. `--format ego_network`
  writes `egos.csv`, `alters.csv`, `edges.csv` and GraphML per network,
  leaving alter names out unless `--option export_names=true`. Network
  Canvas protocols import as pages with `ego_network` schemes. Example:
  `examples/advanced/ego-network/`.
- **Free lists and triad tests** (`free_list`, `triad_test` with `design`
  `auto`, `complete`, `steiner` or `sample`). `--format cultural_domain`
  writes Smith's S and Sutrop's CSI salience, pile-sort co-occurrence (from
  `card_sort`), triad similarity and a cultural consensus model. Example:
  `examples/advanced/cultural-domain/`.
- **Incentivized elicitation.** `price_list` (`holt_laury` and
  `time_preference` presets, or `rows`), `bdm` and `belief_elicitation`
  (`point` or `bins`), paid by an `incentives:` block (`mpl_random_row`,
  `bdm`, `bsr`; `pay: one_random_item | all | sum`; `max_bonus`;
  `only_finished`). Draws are made at export time from `incentives.seed`
  and written out; a placeholder seed is warned about. `--format incentives`
  writes `bonuses.csv` and `bonuses_prolific.csv`.
  `/admin/api/crowd/incentive_bonuses` gives a dry run, pays through Prolific
  only when `expected_total` matches it, records paid batches in
  `<task_dir>/incentive_payments.json`, and answers 409 to a batch that pays
  anyone already paid unless the body has `"repeat": true`. A participant
  whose paid decision has no outcome yet is listed as pending. Example:
  `examples/advanced/incentivized-elicitation/`.

### Linguistics, humanities and citizen science

- **Interlinear glossed text** (`interlinear_gloss`) with Leipzig alignment
  checks and `abbreviations`. Import `flextext` and `toolbox`; export
  `flextext`, `toolbox` and `igt` (`igt.txt` and gb4e `igt.tex`). Example:
  `examples/span/interlinear-gloss/`.
- **Praat and ELAN project import** (`-f textgrid`, `-f eaf`): one item per
  file in a `tiered_annotation` scheme, intervals as pre-annotations, media
  with the same name copied in.
- **Zooniverse import** (`-f zooniverse`): workflow export, classification
  CSV and optional subject CSV; `--zooniverse-workflow`,
  `--zooniverse-subjects`, `--workflow-id`, `--workflow-version`, and
  `--keep-annotators` for volunteers' answers.
- **IIIF** (`-f iiif`, Presentation 3 and 2.x best-effort, from a file or
  URL; export `iiif_annotations`), **W3C Web Annotation** (`-f
  web_annotation`; export `web_annotation`), **PAGE XML** (`-f page_xml`,
  `--page-xml-mode lines|regions`; export `page_xml`) and **TEI** (`-f tei`,
  `--tei-unit`; export `tei`). New `image_region` display for line
  correction. Local files named in an import must sit inside the folders it
  reads from; others are refused and counted. Examples:
  `examples/image/iiif-manifest/`, `examples/text/htr-line-correction/`.

### Ecology and maps

- **Camera traps.** Import `megadetector` (`--md-threshold`, default 0.2;
  `--sequences`) and `coco_camera_traps`; export `megadetector`,
  `camtrap_dp` and `darwin_core`. The classifier score is kept as
  `attributes.classification_confidence`. Example:
  `examples/image/camera-trap-review/`.
- **Spectrogram annotation** (`spectrogram_annotation`). Import `raven`,
  `audacity_labels` and `birdnet` (BirdNET-Analyzer output; Potato does not
  run BirdNET and bundles no models); export `raven` and `audacity_labels`.
  Example: `examples/audio/bioacoustics-boxes/`.
- **Maps** (`geo_annotation`, `task: draw | pin | classify_region`) over a
  GeoJSON outline, a georeferenced image, a GeoTIFF or XYZ tiles. A scheme
  must name its `basemap`; external tiles need `attribution`, and an item's
  basemap may use an external host only if the scheme's basemap names it.
  Export `geojson` and `geo_overlap`. OpenLayers 10.9.0 and geotiff.js 3.0.5
  are bundled. Examples: `examples/image/geo-annotation/`,
  `examples/advanced/dialect-map/`.

### Protein structures and genome loci

- **`protein_structure` display**: mmCIF, BinaryCIF or PDB (optionally
  gzipped, read up to 200 MB) in 3Dmol.js 2.5.5 or Mol* 5.12.0
  (`engine: molstar`, after `potato vendor fetch molstar`); `color_by`,
  `plddt`, `pae_field`, and a residue table that works without WebGL.
- **`genome_locus` display**: igv.js 3.8.9 with a local FASTA `reference`
  and BAM, CRAM, VCF, BED, GFF/GTF, bigBed, bigWig, bedGraph and WIG tracks;
  remote references and tracks need `allow_remote: true`.
- **`viewer_selection`** stores residues or variants picked in a viewer as
  the scheme's value; it has no exporter of its own. Examples:
  `examples/advanced/protein-binding-site/`, `examples/advanced/variant-review/`.

### Exports and vendored libraries

- New exports `web_annotation` (`web_annotations.jsonld`), `data_package`
  (Frictionless Data Package v2 over the CSV export) and `psych_ds`.
- **`potato vendor list|fetch|verify|path`** installs large libraries at a
  pinned, hash-checked version (`fetch --for-config CONFIG` fetches what one
  study needs). Mol* is the only one; nothing is fetched implicitly. Bundled
  libraries now carry their licence files (geotiff.js's LERC, igv.js's
  DOMPurify, pdf.js).

### Security

- `/media/` responses carry `X-Content-Type-Options: nosniff`, and HTML,
  SVG, XML and similar documents get `Content-Security-Policy: sandbox`.
  Error responses (403, 404, 405, 416) carry `nosniff` too.
- `potato import` skips local files outside the input folder (absolute
  paths, `file://`, `../`, symlinks out) with a warning, instead of copying
  them into `media/` or reading them into the data file. The check runs
  where every importer's media is copied, and importers that read from
  other folders (`--image-dir`, `--texts`, the folder above a PAGE `page/`
  folder, a fetched IIIF manifest) declare them.
- DEBUG logging no longer writes the submitted password, request headers
  (session cookie, `X-API-Key`), session values or participants' answers;
  the routes log field names only.

### Other features

- **Multi-frame (enhanced) DICOM volumes.** A directory holding one
  multi-frame file reads as a volume, with each frame placed from its
  functional groups, and a DICOM SEG exported from it refers to the file's
  frames in the file's order.
- **SAML single logout.** When the IdP has a logout service, signing out of
  Potato also ends the IdP session, and a logout the IdP starts ends the
  Potato session it names. Potato acts only on signed logout requests,
  advertises `/saml/sls` in its metadata, and signs its own logout messages
  when `sp_cert_file` and `sp_key_file` are set. `single_logout: false` keeps
  sign-out local.
- **KITTI tracking import.** `potato import` reads the tracking benchmark's
  `label_02/`, `velodyne/` and `calib/` into a point-cloud project: one item
  per sequence, each labelled object a keyframe of its track, placed in the
  lidar frame through the sequence's calibration. `truncated` and `occluded`
  become attributes the `kitti_3d` export reads back; `DontCare` rows and
  gaps in a track are counted.
- **Identity agreement on tracks.** The agreement report adds `identity.mota`,
  `identity.idf1` and `identity.id_switches` between each pair of annotators,
  on point-cloud sequences (3D IoU 0.25) and video tracks (IoU 0.5). Two
  annotators who swap two objects' ids where they cross score 1.0 frame by
  frame; these measures show the swap.
- **Point-cloud sequences load neighbouring frames ahead.** After a frame
  loads, the next, previous and one-after-next clouds (for an octree cloud,
  their first level) are fetched in the background and kept in memory.
- **Pre-annotations on point clouds.** `spatial_annotation` schemes take
  `pre_annotation` objects like image schemes do.
- **Throughput charts.** The Throughput tab adds a histogram of active time
  per item with its percentiles (and a small copy on each annotator's row) and,
  once work spans two or more days, charts of items saved per day and items
  per active hour, with a per-annotator pace line. `/admin/api/throughput`
  gains `time_distribution`.
- **Attributes that change along a track.** `per_keyframe: true` on a video
  track or point-cloud sequence attribute stores its value per keyframe; it
  holds until the next keyframe that changes it. Setting one on an in-between
  frame pins a keyframe there. MOT export and the FiftyOne backend write the
  value at each frame, and agreement scores such attributes over
  object-frames.
- **FiftyOne backend: keypoints, masks, attributes and video.** Keypoint
  fields (as keypoint sets when the field has a skeleton, landmarks
  otherwise), segmentation fields (one mask per class in `mask_targets`),
  label attributes (`select`, `radio`, `checkbox`, `text`) and video frame
  detections (as tracks, loaded back as per-frame detections with `index` and
  `keyframe`) now go out to Potato and come back merged, with agreement.
- **Snapshot deposits.** `potato snapshot deposit` uploads a snapshot's
  files to Zenodo (sandbox draft by default), and
  `potato snapshot verify --dir` checks a downloaded copy against its
  manifest and prints its content hash. A literal credential in the bundle's
  config files (YAML, JSON, `.env`, TOML), a provider-shaped key or a private
  key in any other file, or a config file that cannot be read stops the
  deposit. Annotator ids, which go
  out as stored with every annotator's saved state, need
  `--annotator-ids-public`. Snapshots now also leave out files named under
  `ssl_key` or a `*key_file` key. A published DOI is cited in the dataset card.
- **Authenticity paradata on every task type.** `authenticity.enabled`
  records, per item, when the annotator leaves the page or switches windows,
  copies the item, pastes text that did not come from the page, squeezes
  the window beside another, or shows automation signals (`webdriver`,
  script-generated pointer or key events, clicks with no mouse movement).
  Counts and durations only: copied and pasted text is compared in the
  browser and discarded. The server folds each item's views together and
  raises review/suspect flags (`copy_then_paste`, `copy_then_away`,
  `automation`, `external_paste`, `item_copied`, `away_from_task`,
  `split_screen`, `pointer_teleport`, `synthetic_input`), with thresholds kept server-side and
  overridable under `detection.thresholds`. The admin Behavioral tab gains an
  Authenticity panel with per-item evidence and an `authenticity_risk`
  ranking, including items answered with no paradata at all;
  `export_include_authenticity: true` writes `authenticity.<fmt>`. A notice
  tells annotators what is recorded unless `disclose_to_annotators: false`.
  Example: `examples/advanced/authenticity/`.
- **`interaction_tracking` switch.** The always-on click/focus/scroll tracker
  can be turned off (`interaction_tracking.enabled: false`, enforced by the
  server too) or announced (`disclose_to_annotators: true`). When it is off,
  time per item is still measured from item loads, saves and an `activity`
  mark with no target or detail, so the throughput and adjudication timings
  keep working.
- **3D medical volumes.** `volume_annotation` opens a DICOM series or a
  NIfTI file in three linked views (axial, coronal, sagittal) with window
  presets and window drag. Annotators paint label masks, draw boxes and
  polygons on slices, and interpolate masks between painted slices. An
  RTSTRUCT on the item can provide the starting masks. Exports:
  `volume_nifti` (label volumes in the source geometry) and `dicom_seg`.
  Agreement is 3D Dice per label. DICOM header tags reach annotators only
  when listed in `display_tags`, and identifying ones only when also listed
  in `allow_identifying_tags`; `/media/` refuses raw DICOM and NIfTI files
  unless `serve_raw_medical_files` is on, and series with burned-in
  annotations are refused. Install with
  `pip install "potato-annotation[volumes]"`. Example: `examples/image/ct-volume/`.
- **SAML sign-in.** `authentication.method: saml` signs annotators in at
  their institution's identity provider (Shibboleth, ADFS, Okta, Entra),
  configured from the IdP's metadata, with `/saml/metadata` for the IdP
  administrator. Potato accepts a response only if it (or its assertion) is
  signed by the IdP, answers the request this browser started, is meant for
  this service provider, is inside its validity window and has not been used
  before. An attribute can name the user and another can restrict who signs
  in; a transient NameID is refused as an identity. Needs HTTPS unless the
  IdP is on the same site.
  Install with `pip install "potato-annotation[saml]"` (needs libxmlsec1);
  the Docker image adds it with `--build-arg POTATO_EXTRAS=saml`.
- **Dark mode on annotator pages.** Sign-in, phase, annotation and
  completion pages follow the browser's light or dark setting, with a header
  button annotators can use to switch, remembered per browser.
  `ui.theme: light` or `dark` gives everyone the same theme and hides the
  button. Admin pages stay light. In the light theme, hard-coded neutral
  colours became tokens with the same values; the grey of the links on the
  sign-in and password pages, and of the training progress line, moved to
  the standard muted grey. Component styles, and the inline styles that
  displays and schemas generate, give each light colour a dark twin of the
  same hue with CSS `light-dark()`, which returns the original colour in the
  light theme. Canvas timelines (tiered annotation, rollout and episode lanes)
  take the same twins when they paint and repaint when the theme changes.
- **Sign in with Hugging Face on a Space.** `potato deploy up --provider
  huggingface --hf-oauth` makes annotators sign in with their Hugging Face
  account, keyed by their account id, which survives a rename;
  `--hf-oauth-org ORG` admits only members of that organization (matched by
  handle or id, never the display name an org's owners can set). In a Space the provider entry can be empty: the client
  id, secret and scopes come from the Space, and the callback uses its public
  host. When the login page is framed (the Space's page on huggingface.co),
  sign-in buttons open a new tab.
- **Annotators' answers as a Hub dataset.** `responses: true` on a
  huggingface backup sink also writes `_responses/<annotator>.responses.jsonl`, one row
  per item and scheme, and a dataset card, so
  `datasets.load_dataset("<repo>")` reads them. `potato deploy` turns it on.
- **Whole-slide images.** `viewer: deepzoom` opens pathology slides (SVS,
  NDPI, MRXS, SCN and others, plus pyramidal TIFF) through openslide, cutting
  each tile from the slide's own pyramid, so slides of any size open quickly.
  The tile descriptor reports microns per pixel and objective power. Install
  with `pip install "potato-annotation[wsi]"`. Example:
  `examples/image/whole-slide/`.
- **Point-cloud sequences.** An item whose cloud field lists one cloud per
  frame is annotated as a sequence: a frame bar under the viewer, objects
  tracked across frames by keyframe, boxes interpolated between keyframes
  (drawn dashed), `f` to copy the selected object to the next frame, and
  class and attributes kept per track. Agreement is scored frame by frame,
  and attribute agreement matches whole tracks. Example:
  `examples/spatial/lidar-sequence/`.
- **`kitti_3d` export.** Point-cloud boxes as KITTI 3D labels in the camera
  frame: `label_2` for single clouds and KITTI tracking `label_02` for
  sequences, from each item's calibration, with each box's 2D projection in
  the camera image (which KITTI evaluation needs) and `truncated`/`occluded`
  attributes in their columns. The converter in `kitti3d.py` existed but no
  export format used it.
- **Video tracks in the `mot` export.** Each video becomes a MOTChallenge
  sequence, with interpolated boxes scaled to the video's pixel size (from
  `--option width/height`, the item, or ffprobe) and rows numbered in the
  file's own frames, whatever rate the page counted frames at.
- **Attributes on video tracks and point-cloud objects.** `attributes` now
  works on `video_annotation` schemes in tracking or combined mode (one value
  per track) and on `spatial_annotation` schemes (each box or point), with
  the same panel, defaults, `show_if` and required checks as image shapes.
  `/admin/iaa` reports agreement on each attribute, matching tracks by their
  overlap in time and space and point-cloud objects by 3D box overlap. Video
  keyframes now also store their box as fractions of the picture
  (`bboxNorm`). See *Per-Object Attributes*.
- **Grid labeling: triage schemes, timing and a link.** The grid takes a
  `triage` scheme, with the scheme's own labels and keys, and its decisions
  show on the normal page. Grid saves now record time: the page measures its
  own active time and gives each saved item an equal share, which the
  Throughput tab counts. The annotation page's header links to the grid when
  it is on. See *Grid Labeling*.
- **Key-ordered polling for large buckets.** S3 and GCS sources in live
  prefix mode take `live_ingestion.listing: after_last_key`: each poll lists
  only the keys after the last one read, where the default lists the whole
  prefix every time. For buckets whose new objects always sort after the old
  ones. See *Remote Data Sources*.
- **The no-assistance comparison group covers every assistance surface.**
  `ai_support.holdout` now also withholds administrator keyword highlighting,
  the in-browser click-to-mask and text-prompt segmentation tools, and SAM 2
  video tracking, and option-highlight prefetch skips held-out items. Each
  save now records what the saved answer did with a hint or suggestion
  (`accepted`, `partial` or `rejected`, and the time to decide) on the AI
  usage record. See *AI assist effect*.
- **Issues assigned to you.** The Notes tab counts the open issues assigned to
  the annotator on any item, and the panel lists them with a link to each item
  in their queue. A new webhook event, `memo.issue_assigned`, fires when an
  issue gets an assignee; it carries ids only, never the note's text.
  `GET /api/memos/issues` gives each issue's `position` in the requester's
  queue, and `POST /api/memos` refuses an `instance_id` that names no item.
  See *Memos*.
- **Plugins.** A package can add annotation and display types by declaring a
  `potato.plugins` entry point, and a project turns it on with
  `plugins: [name]`. Only listed plugins load, by entry-point name, never a
  path. A collision with a built-in or another plugin's type, or an error
  inside the plugin, registers nothing. A plugin's scripts and styles are
  served at `/plugin-static/<plugin>/` and loaded on the project's pages.
  `potato plugins` lists installed plugins; the MCP server gains
  `list_plugins` and a `plugin` field on its type listings. An installable
  example is in `examples/plugins/counter/`. See *Plugins*.
- **Langfuse step scores and score configs.** Write-back sends a score per
  step for step-level trace schemes (`process_reward` and the other trace
  types), on the step's own Langfuse observation. With
  `writeback.langfuse.score_configs: true`, each score carries a Langfuse
  score config built from the scheme's labels or scale, attached only where
  every value Potato can send fits it. See *Trace Score Write-Back*.
- **Google Cloud Storage and Azure Blob sources, prefixes, and live object
  stores.** `data_sources` gains `type: gcs` and `type: azure_blob`, and S3,
  GCS and Azure take `prefix` (every JSON, JSONL, CSV and TSV object under it)
  as well as `key`. In prefix mode, `live_ingestion` picks up new objects
  while the study runs, resuming part-way through an object when a batch
  stops there. Live ingestion was database-only. The list of source types now
  comes from one place (the loader's enum). Install with the `s3`, `gcs` or
  `azure` extra. See *Remote Data Sources*.
- **Throughput tab in the admin dashboard.** Items per active hour and the
  median active time per item, for the project, per annotator and per day,
  from each annotator's own interaction events (idle gaps capped at five
  minutes; only saved items count). With the review workflow on, each
  annotator also gets first-pass approval and rework rates.
  `/admin/api/throughput` serves the same report. See *Admin Dashboard*.
- **Memo threads and issues, including issues on image regions.** Notes in
  the Notes panel can be answered: replies sit under the note, take its
  visibility, and follow it if it changes. A note can be raised as an issue,
  open or resolved, with an optional assignee; the author, the assignee or an
  adjudicator resolves it, and the issue records who did and when. With a
  shape selected on an image, a note can be attached to that shape, and its
  badge selects the shape again. The admin overview counts open and resolved
  issues (`/admin/api/memo_issues` lists them); `/api/memos` gains
  `POST /<id>/reply`, `status` and `assignee` on `PATCH`, and
  `GET /issues?status=&assignee=me`. Existing project databases gain the
  thread table on first use. See *Memos*.
- **Trace score write-back to Langfuse and LangSmith.** With
  `trace_ingestion.writeback`, a trace ingested from Langfuse or LangSmith gets
  its merged answer back once `min_annotators` people have judged it (or after
  adjudication, with `trigger: adjudicated`): a Langfuse score or a LangSmith
  feedback per scheme, named `potato.<scheme>`, with the annotator count, the
  distribution of answers and the pairwise agreement in its comment and
  metadata. Delivery runs from a SQLite queue with retries; a changed answer
  replaces the earlier score and an unchanged one is not re-sent.
  `/admin/api/trace_writeback` reports the queue. See *Trace Score Write-Back*.
- **Citable project snapshots.** `potato snapshot create|list|show|diff|tag|verify`
  freezes a project's config, data, annotations and databases under an id
  like `20261019-120000-335ae51e`, with a content hash over the config, data
  and answers, read-only files, and Paper Mode's agreement summary. `create`
  writes nothing when nothing changed; `diff` reports items, annotators and
  answers added, removed or changed and the change in alpha; `verify`
  re-hashes a snapshot from its own bundle. The publish page has a Snapshots
  card (`/admin/api/snapshots`), and every publish freezes a snapshot and
  names it in the dataset card's citation section. See *Project Snapshots*.
- **FiftyOne annotation backend.** `view.annotate(..., backend="potato")`
  writes a FiftyOne view out as a Potato project for several annotators
  (`annotations_per_item`), with any existing labels as pre-annotations.
  `dataset.load_annotations()` brings back one merged label per sample
  (majority class; boxes matched by overlap and averaged; an adjudicator's
  decision where there is one), optionally each person's labels in
  `<field>_<username>`, and stores Krippendorff's alpha and the geometry
  agreement report in `dataset.info["potato_agreement"]`. Classification,
  classifications, detections, polygons and polylines on images. Install with
  `pip install "potato-annotation[fiftyone]"`. See *FiftyOne Annotation
  Backend*.
- **Measure whether AI assistance changes the answers.**
  `ai_support.holdout: {fraction, salt}` withholds every assistance surface
  (pre-annotations, hints, option highlights, visual AI, critique, chat, the
  inline judge, PRM pre-labels) from a random, stable share of (annotator, item)
  pairs, using the same checks as the labeling engine's blind items. A new
  **AI influence** admin tab (`/admin/api/ai_influence`) compares the groups per
  scheme: agreement with the model's answer, gold accuracy and alpha within
  each group, with a bootstrap interval on the difference. See *Measuring AI
  Influence* and `examples/ai-assisted/assist-holdout/`.
- **Grid labeling.** `grid_view: {enabled, scheme, page_size}` serves
  `/annotate/grid`, a page of tiles for one radio or multiselect scheme: select
  tiles by click, Shift-click, Ctrl/Cmd-click or arrow keys, apply a label by
  button or number key, and save the page. Items come from the annotator's own
  assignment and saves go through `/updateinstance`, so assignment, the
  per-item cap, quality control and agreement count grid labels like any
  others. Attention checks and gold items are placed among the tiles at the
  configured frequency and scored as on the normal page. See *Grid Labeling*
  and `examples/classification/grid-view/`.
- **Per-object attributes, with agreement over them.** An `image_annotation`
  scheme can declare `attributes`: typed fields (`select`, `multi`, `text`,
  `number`, `bool`) that the annotator sets for each shape in a panel under the
  image, with per-label scoping, defaults, `show_if` conditions and `required`
  (Next is refused, and the banner says how many shapes still need one).
  `/admin/iaa` reports Krippendorff's alpha per attribute over the objects two
  annotators drew in the same place (nominal for select and bool, interval for
  number, MASI for multi) with raw percent agreement beside it. COCO export
  writes them under `attributes` and the COCO importer reads them back; the
  CVAT, KITTI, MOT and Darwin exporters already wrote them. See *Per-Object
  Attributes* and `examples/image/object-attributes/`.
- **Label Studio and Argilla projects import whole.** `potato import` reads a
  Label Studio JSON export (with its labeling config XML via `--ls-config`)
  and an Argilla 2.x dataset (a `to_disk` folder, a `to_hub` snapshot, or
  `-f argilla --hf-dataset <repo>`). Questions become annotation schemes, model
  suggestions become pre-annotations with the model and score kept in a
  `prediction_sources` column, and with `--keep-annotators` each source
  annotator's answers become that person's saved work, so agreement between
  them is reported as soon as the server starts. Label Studio spans are
  converted from UTF-16 offsets to code points. Unsupported questions (Label
  Studio Pairwise, Ranker, Taxonomy, BrushLabels, relations; Argilla ranking)
  are left out and counted. Argilla's `records.json` does not record whether a
  response was submitted, so a `to_disk` import keeps every response and says
  so; a `to_hub` import keeps only submitted ones. With `--keep-annotators` the
  generated project closes enrolment to the imported names and starts
  passwordless, since the source tools' passwords are not exported. See
  *Coming from Label Studio* and *Coming from Argilla* in the guides.
- New deploy preflight finding D022 (error, public deployments): annotator
  accounts that hold saved work but have no password, on a study that does not
  require one. Anyone who knows such a name could sign in as that person.

### Validation

- **`potato validate` now checks the keys on each annotation scheme against
  its type.** A key the type does not read, such as `totally_made_up: 3` on a
  radio, `default_low` on a range_slider or `lables` for `labels`, used to load
  silently and pass `--strict`. It is now reported as an unrecognized key, with
  a suggestion when one is close, and `--strict` fails on it. Schemes in phase
  page files (`phases.<name>.file`, JSON, JSONL or YAML) are checked as well as
  inline ones. The check found 14 such keys in the shipped example configs, 20
  unread `id` keys in their phase files, and 22 in docs snippets, all removed or
  corrected:
  - The slider snippets in the schema gallery and configuration guide used
    `min`, `max` and `default`. A slider requires `min_value`, `max_value` and
    `starting_value`, so the snippets failed validation as written.
  - `docs/agent-evaluation/web_agent_annotation.md` described `per_step: true`
    as giving a scheme one answer per trace step. Nothing implements it; the
    page now says so and points to `process_reward`.
  - `hierarchical_multiselect` documented `expand_depth`, which nothing reads.
    The tree always starts collapsed.
  - Also removed: `horizontal` and `single_select` on multiselect, `colors` on
    span (use a `color` on each label), `slider_min`/`slider_max` on
    confidence (`min_value`/`max_value`), and `title`, `display_config`,
    `dynamic_labels` and `sequential_key_binding` on types that do not read
    them.
- Four keys the code reads were missing from the registry and are now
  declared: `ai_support` and `keybinding_strategy` on every scheme type,
  `propagation` on video_annotation, and `option_randomization` on multirate.
- A display option whose value is not the type its default is, such as
  `screenshot_max_height: tall` on a web_agent_trace, is now a validation
  warning. It used to fail only at render time, when the page fell back to
  plain text.
- An enabled `labeling_engine` with `contracts: []` is now a warning. It
  validated clean and then accepted no machine label.
- The validation report has a `notes` list carrying the deprecation notes for
  `pre_annotation`, `icl_labeling` and `judge_calibration`. The CLI printed
  them only to stderr, once per process, so the MCP `validate_config` tool
  never returned them. Notes never fail `--strict`.
- New `validation.acknowledge`: a list of warning texts a study expects, so
  `--strict` stops failing on them. A warning containing an entry is listed as
  acknowledged and not counted. Entries shorter than 12 characters are
  refused, and an entry that matches no warning is reported. The running
  server ignores the block and still logs the warnings.

### Fixes

- `incentive_bonuses` takes `"skip_paid": true` to pay only participants no
  recorded batch has paid; the dry run lists `already_paid` and
  `unpaid_total`.
- Ibex list values other than `L1`…`Ln` (`List1`) import as lists of those
  names instead of dropping their rows; Message, Form and Html screens are
  reported as not imported.
- A `taxonomy_file` whose top level is a list is refused with an error that
  names the file and the shape it needs.
- The `cultural_domain` export is offered only when there are answers it can
  use, and an export that would write nothing fails with a message naming
  `--option consensus_schemes`.
- A `url_direct` login counts as a Prolific id for bonuses whatever the case
  of `login.url_argument` (`prolific_pid` works).
- **Interpolation filled in slivers.** Between two volume outlines that do not
  overlap, the slices next to the empty middle came out as a few pixels each.
  A blended slice under a tenth of the smaller painted outline now counts as
  empty and is reported with the others.
- **KITTI tracking calibration files lost their lidar transform.** They write
  `R_rect` and `Tr_velo_cam` without a colon, and the parser skipped lines
  without one, so the lidar frame was taken to be the camera frame. Both
  layouts now read the same.
- **A narrow agreement page scrolled sideways.** The screen-reader text on
  each banded value escaped the metric table's scroll container and widened
  the page past the table.
- **A point-cloud attribute edit right after deleting a keyframe was lost.**
  The panel stayed bound to the deleted keyframe's object, because the
  interpolated object that replaced it had the same position in the list on
  the same frame.
- **Landmark agreement counted any two landmarks as the same point.** The
  distance tolerance was 10 units, meant for pixels, but landmarks are stored
  normalized to [0, 1], so two landmarks at opposite corners scored 0.89 and
  matched. Normalized landmarks now score 0 at 5% of the image apart.
- **Imported masks without a colour all drew in one colour.** A pre-filled
  mask with an empty `color` now takes its label's colour.
- **The video tracker's time readout stayed at 0:00 / 0:00** on videos with no
  audio track (Peaks.js does not start on them). It now reads the time and
  duration from the video element.
- **The deploy preflight missed credentials under longer key names.** Its
  literal-credential check (D006) matched key names exactly, so
  `admin_api_key: <literal>` passed and a repo-backed deploy (a Hugging Face
  Space) published it. Names ending in `_api_key`, `_secret`, `_token` or
  `_password` now count; names ending in `_env` hold a variable's name and do
  not.

- **Docs said Potato could not read whole-slide images,** and that it had no
  per-object attributes, point-cloud sequences or SAML; all four shipped in
  this release. The comparison and media-ingest pages are corrected.
- **An armed image label's name was dark grey on the purple chip.** A rule
  forcing page text onto every span in a form put it at 2.3:1. The image
  toolbar's armed label and tool now use the chip's white.
- **Conversation-tree speakers changed colour on every restart.** The colour
  came from Python's `hash()` of the name, which is salted per process; it
  now comes from a stable hash.
- **Some components turned dark on a light page.** Dialogue turns, triage
  and entity-linking panels had `prefers-color-scheme: dark` rules, so on a
  computer set to dark they used dark-theme colours inside an otherwise light
  page. They now follow the page's theme.
- **The `huggingface` sign-in provider never worked.** Config validation
  demanded a `discovery_url` for it, and the backend registered it without
  its OpenID metadata, so the sign-in redirect failed. Both are fixed, and the
  SSO guide's Hugging Face example now uses the keys the backend reads.
- **Deep-zoom images were invisible.** The drawing layer sat over the
  tiled viewer with an opaque background, so `viewer: deepzoom` loaded
  every tile and showed an empty grey box. The layer is now transparent in
  that mode.
- **Previous from the last item could end the study.** Once every item had
  an answer (an image item has one as soon as it is visited), pressing
  Previous to check an earlier item showed the completion page. Going back
  now starts a review that ends only when Next reaches the end of the list,
  or when the user moves to another phase, page or IBWS round.
- **Saving erased the record of an accepted AI suggestion.** Deciding a suggestion from
  the saved answer overwrote `suggestion_accepted`, so an annotator who
  clicked accept and then saved a different answer left no record of the
  click. The click now stays, marked `accept_clicked`, and `decision` holds
  what the save did with it. The admin dashboard's AI usage counts go by
  `decision`, so that case counts as a reject.
- **`python -m potato.export` resolved project files against the shell's
  directory.** Exporters received the config's relative `task_dir`, so media,
  calibrations and the telemetry store were looked up relative to wherever
  the command ran. The export CLI now passes the resolved project directory.
- **The KITTI example's scenes changed on every regeneration.** Its generator
  seeded from `hash()`, which Python randomizes per process; it now uses a
  stable checksum.
- **Video object tracks were never saved.** In tracking mode the tracker kept
  its tracks to itself: the page overrode a save function nothing called and
  restored from one that does not exist, so tracks drawn in `tracking` or
  `combined` mode never reached the server and were gone on the next item.
  Every change to a track is now saved with the scheme's answer and restored
  when the item is opened again.
  A page may now hold only one video scheme in tracking or combined mode, and
  a config with two is refused at startup: the tracker's keyboard shortcuts
  act on the whole page, so a second tracker would save every track as well.
- **`live_ingestion` that is not a mapping is refused for every source type.**
  Only database sources checked it; an S3, GCS or Azure source with
  `live_ingestion: true` passed validation.
- **The Langfuse poller ingested nothing.** It was started without the
  callback that adds a trace to the project, so every trace it fetched was
  dropped; it also read the trace list's observation ids as observations. It
  now adds each trace as an item, and reads Langfuse v4's Observations API,
  which self-hosted Langfuse v4 requires and Langfuse Cloud will require from
  2026-11-16, falling back to the older traces API on servers without it. A
  trace is taken once its run has finished (its root span has arrived), so a
  long LLM call is not cut off. New source keys: `lookback_hours`,
  `settle_seconds` and `max_trace_seconds`. Checked end to end against a
  self-hosted Langfuse 4.63.
- **`potato validate` now checks survey-phase question files.** A phase file
  with an unknown `annotation_type` passed validation and stopped the server
  at boot; validation and boot now run the same check.

- AI-assistant usage telemetry recorded the scheme as its position ("0",
  "1", ...) instead of its name, so the save path never matched an event to
  the annotator's final answer. It now records the name.

- **A deploy button backed up every deployment to the author's storage.**
  `potato deploy button --hf-backup-repo` wrote the author's dataset into
  `potato.deploy.yaml` with `restore_on_boot` on. A deployer without write
  access to it got failing backups, one with write access sent their
  annotations there, and a new deployment could restore the author's
  annotators. Each deployer now names their own destination at deploy time:
  `POTATO_BACKUP_HF_REPO`, or `POTATO_BACKUP_S3_BUCKET` with optional
  `POTATO_BACKUP_S3_REGION` and `POTATO_BACKUP_S3_ENDPOINT`. Heroku and
  Render ask for these with no default, and the AWS template takes them as
  required stack parameters. `button` ignores `--hf-backup-repo`, `--hf-token`,
  `--s3-bucket`, `--s3-region` and `--s3-endpoint` and says so. Regenerate an
  existing button with `--force`. The Railway steps now warn that a template
  shares the author's backup storage.
- A backup sink whose dataset or bucket comes from an unset `${VAR}` logs an
  error naming the variable instead of trying to back up to the literal text.
- `potato deploy up --provider huggingface` without huggingface_hub said to
  install `potato-annotation[deploy]`, which does not include it. It now says
  `potato-annotation[huggingface]`.
- **Imported per-object attributes were lost on the first save.** The CVAT,
  KITTI, MOT, Darwin and VIA importers put each shape's attributes (CVAT
  `<attribute>` elements, KITTI truncation and occlusion, MOT track id and
  visibility) on the object, but the image annotation page rebuilt every
  restored shape without them. Saving an imported item wrote the shapes back
  bare, and a CVAT or KITTI export lost those values with no warning. Restored
  shapes and masks now keep `attributes` through edits and saves.
- `potato import -i annotations.xml` rejected every single-file CVAT and
  Pascal VOC export as "neither JSON nor newline-delimited JSON". Only the
  directory form worked. An XML file now goes to the XML importers, with or
  without `-f`. A JSON file that starts with a UTF-8 byte-order mark also
  imports now, instead of failing to parse.
- **`grid_view` beside another required scheme is refused at validation.**
  An item labelled in the grid counts as done and is not shown on the normal
  page again, so the other scheme went unanswered on every grid item and the
  study finished anyway.
- The grid page receives `ui.theme`: a forced theme applies there, and under
  `auto` it has the same toggle as the annotation page.
- An unknown `annotation_type` names the installed plugin that provides it
  ("add `plugins: [counter]`") instead of only listing built-in types.
- `potato validate` checks `volume_annotation` values (`tools`, `views`,
  `brush_size`, `window_presets`, `default_window`, `display_tags`), which
  the generator otherwise turned into an error card on every page.
- Media errors no longer show the server's absolute file paths.
- **A slider with a fractional step stored whole numbers.** The slider read
  its value with `parseInt`, so a 0-1 slider with step 0.1 stored only 0 or
  1. It now keeps the step's decimals, and snaps to steps counted from
  `min_value`.
- **A survey-only study exported no phase answers.** With no item
  annotations, CSV, TSV and JSONL refused to export or listed a file they
  never wrote. With `export_include_phase_data: true` they now write the
  phase answers (CSV and TSV also authenticity, participants and trials)
  and say that `annotations.<fmt>` was not written; without the key, the
  error message names it.
- **Imported dropdown answers were dropped.** `select` answers in a project
  written by `potato import` are now saved, and an importer's media files are
  copied into the new project.
- **ELAN time slots without a time read as 0.0,** which gave segments that
  ended before they started. They are now interpolated from the neighbouring
  slots, in transcript ingestion as well as the new EAF import.
- `potato import` reports a file that is not UTF-8 as an error instead of a
  traceback.

### Documentation

- Amazon Mechanical Turk closed on 30 September 2026. The MTurk and
  crowdsourcing pages say so; an MTurk config still loads, so an archived
  study's server starts and its annotations export. The CloudResearch
  Connect and SONA entries describe the shipped providers.
- New guides: Coming from jsPsych, Qualtrics, REDCap, ODK, Network Canvas,
  Ibex and Zooniverse; Content Analysis, Cultural Domain Analysis,
  Perceptual Dialectology, Digital Humanities Formats, Camera Traps,
  Bioacoustics, Structural Biology, Genomics and Linguistic Fieldwork.

### Compatibility

- `defusedxml` is now a required dependency. The FLExText, PAGE XML, TEI and
  LimeSurvey importers use it to refuse XML entity expansion.
- Annotator pages follow the browser's light or dark setting (`ui.theme`
  defaults to `auto`); `ui.theme: light` keeps them light.
- In the browser, `equals` against a multiselect with two or more options
  ticked is now false, as on the server (it compared the comma-joined text,
  so `equals: "a,b"` matched); with one option ticked it still matches that
  option in both. Use `contains` to test whether an option is ticked. On the
  server, `matches` on an
  unanswered question is now false, as it already was in the browser. In
  both, `length_*` on a multiselect counts options instead of characters.
- `potato import` without `-f` tries the survey importers first. A COCO file
  whose images carry `seq_id` imports as `coco_camera_traps`, an `http(s)`
  input goes to the IIIF importer, and tab-separated `.txt` files shaped like
  Raven or Audacity tables go to the bioacoustics importers.
- `/media/` serves `.gz`, `.bz2`, `.xz`, `.br` and `.Z` files as
  `application/octet-stream` without `Content-Encoding`, so the browser no
  longer inflates them; HTML opened from `/media/` runs no scripts.
- `/api/spans/<id>` answers 403 after a screen-out, and during the login,
  consent, prestudy and instructions phases, so item text is not served
  before a screening page is passed.

## [2.11.1] - Debug Without --host, Image Classifiers and Prelabels After a Restart

This release restores `--debug` on the default bind, which 2.8.2 through
2.11.0 refused. It also adds image classifiers to model training, lets a run
prelabel items nobody has labelled yet, and fixes prelabels that were lost on
every restart.

```bash
pip install --upgrade potato-annotation
```

### Image classification

- **Model training trains image classifiers.** A radio or multiselect scheme
  whose items name image files is now treated as an image corpus, and the
  `sklearn-text` trainer fits it on CLIP embeddings unless the run names a
  vectorizer. It used to fit TF-IDF on the file paths. `/media/...`
  references resolve against `media_directory`, and rows whose image is
  remote or missing are left out of training with a warning instead of
  becoming blank embeddings, and get no prediction. A text item that also
  carries a remote `image_url` is still a text item. The saved model does not
  contain the CLIP weights.
- **Image active learning works as documented.** `vectorizer: {name: image}`
  (or `clip`) builds the CLIP vectorizer, and every scheme, radio and
  multiselect included, gets the item's image. `image` was not a name the
  manager could build, so such a study was ranked by TF-IDF over file paths.
  `/media/...` references are read from `media_directory` and `image_root`
  defaults to `task_dir`; a retrain where most training images cannot be
  read fails with an error instead of ranking the queue on blank vectors.
- **The labeling engine distils image classifiers.** On an image study
  (`labeling_engine.distill.modality`, default `auto`; `image_field`) the
  distilled tier is a CLIP-embedding classifier and abstains on images it
  cannot read. A new tier is trained when the accepted labels have doubled
  since the last one.
- **Prelabels for unlabelled items.** `model_training.writeback.include_unlabeled:
  true` makes a run predict on the items nobody has labelled yet, and
  prelabel them under the usual write-back checks. A run used to predict only
  on its held-out val and test items, which are already labelled, so
  write-back never reached the items a prelabel is for.
- **Write-back prelabels show without a `pre_annotation` block.** They used to
  render only when an enabled `pre_annotation` block named the same `field`.
  A prelabel an earlier run left on an item a newer run trained on is taken
  down, and withdrawing a run's predictions takes its prelabels off the items
  at once rather than at the next restart.
- New page: [Model Training](docs/ai-intelligence/model_training.md).

### Fixes

- **`--debug` starts again without `--host`.** Since 2.8.2 a debug server
  on the default `0.0.0.0` bind refused to start unless `--host 127.0.0.1`
  was given, so `potato start config.yaml --debug` failed. It now starts on
  any bind and other machines can reach it. The admin-key bypass applies to
  requests from the machine the server runs on (loopback, no proxy
  forwarding header), on a `127.0.0.1` bind too, where 2.11.0 also let
  forwarded requests through. The media endpoints that fetch a caller's URL
  answer without a login only to those requests as well. The Werkzeug
  interactive debugger is still served only on a `127.0.0.1` bind.
  `POTATO_ALLOW_REMOTE_DEBUG` is no longer read. `--debug` alone keeps the
  login page; `--debug-phase` signs every visitor in as `debug_user`.
- **A text model trained on URLs.** Items with a `url`, `path` or `file_name`
  field gave the trainer that value instead of the text. A text vectorizer now
  always reads the text, and the model card records which input a model was
  fitted on.
- **Password resets failed under SSO.** With `method: oauth` and
  `allow_local_login`, the admin reset link, `/reset/<token>` and
  `potato reset-password` raised for every account. Local accounts can now be
  reset. For an SSO identity the admin routes answer 409, no reset link is
  issued, and the CLI says the provider manages the password.
- **`ai_support` refused OpenRouter.** `endpoint_type: openrouter` (and
  `open_router`, as the docs show) is accepted.
- **Prelabels did not survive a restart.** The startup replay of stored
  predictions ran before any item was loaded, so it failed on the first one
  ("Could not restore model predictions") and the model review queue emptied
  on every restart. It now runs after the items load, and applies the same
  checks as write-back: the leak guard, the confidence floor and reviewer
  rejections (it applied only the scheme check, and every prediction is
  stored, a run's training items included).
- **CSS lengths with units.** `max_height: "50vh"` and similar became
  `50vhpx` in the text, PDF, code, spreadsheet and live and web agent
  displays. A unit is now kept; a bare number still means pixels. The web
  agent trace display raised on any string `screenshot_max_height` and the
  page showed the item's text field instead.
- `labeling_engine.distill.image_field` must be a field name.
- The embedding vectorizers declare scikit-learn tags, which scikit-learn
  1.8 will require.

### Documentation

A review of the docs against the code for the 2.9 to 2.11 releases. It
corrected wrong commands (`potato export`, the export CLI's flags), wrong
URLs (curation routes, `/go_to`), wrong defaults and response shapes, stale
counts (now checked by tests), keys documented in the wrong place, the debug
`--host` requirement, the Hugging Face Spaces and backup pages, and SSO
behaviour, and added successor notes pointing older machine-labeling
features to the labeling engine.

## [2.11.0] - The Labeling Engine

Potato can now label a dataset with models and use people to measure how
often the models are wrong. You declare what the finished labels must
satisfy; the engine asks people for a blind random sample, tests the machine
labels against it, accepts what the test supports and sends the rest to
people. The result is the dataset plus a certificate that says what was
tested and on how many human labels.

```bash
pip install --upgrade potato-annotation
```

### The labeling engine

Turn it on with a `labeling_engine` block and `assignment_strategy: engine`.
See [the documentation](docs/labeling-engine/overview.md).

- **Sources.** LLMs, vision-language models, decision models (Laya, and any
  `/v1/systemone` server such as Jev or OpenJev), YOLO detectors, LLM judges
  (with a label-order swap), juries, models trained on the study's own
  labels, and labels you already have. Sources are tried in cascade order;
  people come after the last.
- **Confidence.** Verbalized, k-sample agreement, or token log probabilities
  (one call, usually the best calibrated, on vLLM and OpenAI-compatible
  servers).
- **Contracts.** `selective_risk` (at most a stated share of accepted machine
  labels wrong, with stated confidence; Learn-then-Test on held-out labels),
  `ppi` (prevalence or mean intervals corrected for the machine's error,
  valid whatever its quality), `no_worse_than_human` (the alternative
  annotator test), `budget_first` (what a human budget buys),
  `distributional` (closeness to how people split on subjective items, with a
  split-half noise ceiling) and `threshold_legacy` (for translated configs).
- **Modalities.** One-of-N, ordinal, numeric and multi-label schemes; image
  regions; audio, video, temporal-grounding and tiered segments; 3D objects;
  and agent-trace step labels. Regions, segments, 3D objects and traces are
  scored with the measures the agreement report uses.
- **People.** Team, crowd (Prolific; a dry run unless live spend is turned on
  and `budgets.human_usd` is set) and solo pools. Calibration requests are
  random with recorded inclusion probabilities, and blind: while a person
  holds one, and after they have answered it, the page shows no
  pre-annotation, inline judge or AI help, and the AI routes answer 403.
  Contested items go to adjudication. When every item has a label or the
  human budget is spent, annotators reach the completion page (and a crowd
  completion code) instead of waiting.
- **Acceptance.** A machine label is accepted only when every
  `selective_risk` and `threshold_legacy` contract on its scheme is met. When none can be (a
  contract is infeasible, or nothing more is being sampled), the remaining
  items go to people within the budget.
- **Audits** watch accepted labels with an anytime-valid confidence sequence.
  A breach stops acceptance on that scheme (`features.drift`, on by default),
  and certifying again starts a new sequence.
- **Runs** are resumable and repeat no model call after a kill. Every call is
  logged with tokens, latency, cost and cache hits; prompts and replies are
  stored as hashes. Model and human-label budgets stop spending before they
  are exceeded. Optional PII masking for third-party APIs.
- **Distillation and optimization.** Train a cheap model on the study's
  labels and put it first in the cascade (cert and audit items never go into
  the training set); report cheaper cascades and better prompts, scored on
  dev labels only.
- **Interfaces.** `potato label run|status|certify|certificate|export|calls|
  distill|optimize|migrate-config` (`certify --retest` to test a rule that
  only dev labels changed; each test spends part of the error budget, so
  checking progress spends none); `/api/engine/v1`; five `engine_*` MCP
  tools; `potato.labeling_engine.sdk.Study`; and an admin page
  (`/admin/labeling-engine`) with contract status, the error-against-coverage
  curve, reliability per source, requests and the call log.
- **Exports.** `potato label export` writes labels with provenance, the
  certificate (JSON, Markdown, HTML), a dataset card and the call log. CSV,
  Parquet and Hugging Face exports gain `engine_purpose` and
  `engine_request` columns. Publishing and Paper Mode leave machine raters
  out of gold labels and agreement figures.

Older keys keep working. `icl_labeling`, `judge_calibration` and
`pre_annotation` print a note naming their engine equivalent;
`potato label migrate-config` writes it. Solo Mode and judge alignment are
not deprecated, and mirror their predictions into the engine when it is on.

Three examples under `examples/labeling-engine/` cover text sentiment,
images (boxes and a has-person label) and agent-trace judging.

### Solo Mode and LLM labeling (since 2.10.3)

- `solo_mode.suggestions` withholds the LLM's label on all items or a
  sample, and the handoff reads agreement on the blind items, since a shown
  suggestion anchors the person checking it.
- `ai_budget.cap_usd` is checked before labeling starts and before each
  batch, with spend recorded for each model called.
- A response cache (`solo_mode.cache`), a gold set with prompt trials
  (`solo_mode.gold`), a prompt-sensitivity check, a labeling jury
  (`solo_mode.jury`) and curriculum ordering
  (`instance_selection.curriculum`).
- Decision-model endpoints: `systemone` (hosted Jev, OpenJev on vLLM, Laya's
  server) and `laya` (in-process). `GET /admin/api/alt-test` runs the
  alternative annotator test on a declared machine annotator.
- Edge-case fields are now part of the response schema. Guided decoding on
  vLLM never returned them, so edge-case discovery during labeling did
  nothing.

### Agreement

- `/admin/iaa` now reports `spatial_annotation`, `temporal_grounding`,
  `tiered_annotation` and the agent-trace schemas (`process_reward`,
  `trajectory_eval`, `tool_call_review`, `failure_attribution`,
  `gui_trajectory`). They were skipped as unsupported. Temporal grounding
  (`{"events": ...}`) and tiered annotation (`{"annotations": {tier: ...}}`)
  are read in the shapes their widgets store.
- `/admin/api/agreement` no longer reports structured schemes (agent traces,
  segments, regions, 3D objects). Reduced to label names, every annotator
  agreed perfectly; it points to `/admin/iaa`, which matches the structures.
- Two identical zero-length segments (instants) now count as agreeing; they
  scored as complete disagreement.
- Paper Mode and the agreement module compute Cohen's kappa through the same
  function as `/admin/iaa`.

### Fixes that affect 2.10 studies

- **An image page saved a prefilled answer on its own.** On an
  `image_annotation` scheme with `pre_annotation`, the canvas re-laying itself
  out after load saved the prefilled shapes as the annotator's answer before
  they touched anything, so an untouched item counted as answered. Only an
  edit saves now.
- **Solo Mode's "Generate prompt" never called a model.** Setup stored the
  task description wrapped in a sentence. It now asks the revision model to
  write the first prompt, and falls back to the description, saying so, when
  there is none.
- **Refusals over `potato mcp connect` looked like successes.** A refused tool
  call (a missing permission, a bad parameter) came back with `isError:
  false`; it is now a tool error carrying the server's message.
- **The full-study skeleton example had a dead key.**
  `training.feedback.enabled` is not a key; the example now sets
  `feedback.show_explanations`.
- **Images on hosts without CORS headers did not load.** The canvas asked
  for every image with CORS, and a host that sends no
  `Access-Control-Allow-Origin` header (cocodataset.org is one) refused, so
  the page showed "Failed to load image". It now loads such an image again
  without CORS. Drawing works; region fill and SAM and text-prompt
  segmentation, which read the image's pixels, say why they cannot.
- **A pre-annotated shape without a `color` was dropped.** The item showed
  "Annotations: 0" with no warning. The shape now takes its label's colour.
- **Idle sessions were never signed out.** The idle-timeout check was
  registered on an app object that `potato start` discards, so
  `session_timeout_minutes` had no effect.
  It now runs on the app that serves requests: a session idle for 8 hours
  (the default) is cleared and the next request goes to the login page.
  Kiosks and shared lab machines that stay signed in overnight will start
  seeing sign-outs; raise `session_timeout_minutes` where that matters.

### Bug fixes

- **Persistence committed other threads' transactions.** `get_db` re-ran the
  migration script on every cached call, which committed whatever another
  thread had open on the same connection.
- **Adjudication counted machine raters.** `try_enqueue_item` let machine
  annotators trigger adjudication, ignored `min_human_annotations`, and
  crashed formatting a missing agreement score.
- **Prolific auto-scaling counted machines and ignored per-item caps.** The
  number of places to open now counts only human annotations against each
  item's cap.
- **LF extraction failed on endpoints that return parsed JSON.** vLLM,
  Ollama and OpenRouter return an already-parsed reply, so labeling-function
  extraction never produced a function on those backends.
- **Annotation, admin and adjudication pages.** Fixes from a UI audit
  include a leftover keydown logger that echoed every key an annotator
  pressed to the browser console, span highlights that left the text under
  them at about 2:1 contrast (now about 12:1), agent-trace panes clipped at
  500px, and an adjudication confidence that started filled in and was lost
  when a decided item was reopened.
- **Deploy checks passed with a missing extra.** `potato deploy check` now
  reports BLOCKED (`ok: false` with `--json`) and `up --dry-run` refuses,
  instead of passing and then failing at create time. Every deploy target
  now defaults to the image tag of the installed version, not `:latest`.
- **Registering an existing account.** `/register` with a known username
  says "already exists. Log in instead." Its error pages now render with the
  task's title, password field and SSO buttons.
- `potato/user_config.json`, three 2020 test accounts read by nothing, is
  removed.

## [2.10.3] - Agreement, Deploy Button and Pyodide Fixes

Three fixes for bugs found in 2.10.2 after it was published.

```bash
pip install --upgrade potato-annotation
```

### Bug fixes

- **`/admin/api/agreement` when everyone agrees.** If every annotator gave
  the same answer on every item, the schema came back as
  `{"error": "float division by zero"}`. Chance agreement is 1 in that case,
  so alpha and both kappas are undefined. The route now reports them as
  `null`, with `percent_agreement` 1.0 and the same note `/admin/iaa` gives.
  `overall` leaves the schema out of its averages.
- **`potato deploy button --dry-run` stays offline.** Without
  `--hf-backup-repo`, the dry run asked HuggingFace who the token belonged
  to, and a bad token ended in a traceback. The dry run now uses the
  placeholder `<hf-account>/<name>-annotations`, as `potato deploy up
  --dry-run` does. A real run reports a rejected token as an error message.
- **Importing Potato no longer hashes a password.** `potato.authentication`
  computed a PBKDF2 hash at import, used to make failed logins for unknown
  usernames take as long as real ones. That cost every process 100,000
  PBKDF2 iterations at startup, CLI tools included, and broke the import
  under Pyodide, whose `hashlib` has no `pbkdf2_hmac`. The hash is now made
  the first time an unknown username tries to log in.

## [2.10.2] - Security, MySQL, Agreement and Packaging Fixes

This release fixes features that did not work from a pip install or the
published Docker image, closes several ways to sign in as someone else,
makes the MySQL backend work, and corrects agreement statistics that could
be wrong in reported results. Upgrade if you install Potato with pip,
deploy it with `potato deploy`, use SSO or MySQL, or report agreement
numbers from Potato.

```bash
pip install --upgrade potato-annotation
```

If you published agreement numbers from an earlier version, recompute them:
see [Agreement statistics](#agreement-statistics) below.

### Security

- **SSO accounts could be signed into with any password.** On a task with
  OAuth, the password form accepted any password for an account a provider
  had registered. SSO identities now never authenticate by password, local
  accounts (`allow_local_login`) cannot take an SSO user's name, an SSO-only
  task shows only the provider buttons, and `/register` answers 403.
- **Losing `user_config.json` let a stranger take over an annotator.** With
  the MySQL backend, anyone could register an existing annotator's username
  and inherit their work. Registration now checks the database.
- Potato now also refuses cross-site requests to the admin crowdsourcing
  routes, such as worker payments, usernames that are paths, dashboard viewers taking over accounts, debug
  mode on a public address, access to other users' live-agent and
  coding-agent sessions, MCP exports written outside the exports folder, and a Clerk
  session for a different username.

### pip and Docker

- **`ai_support` failed at startup.** The wheel left out `potato/ai/prompt/`,
  so the server stopped with "Default annotation directory does not exist".
- **Survey instruments stopped the server.** The wheel left out
  `potato/survey_instruments/`, so a study with an instrument such as `tipi`
  in a pre- or post-study phase failed with "Failed to load phase", even
  though `potato validate` passed it.
- **pip installed a top-level `tests` package.** Potato's own test suite went
  into site-packages beside `potato`, where `import tests` in your project
  could pick it up.
- **Every Docker boot logged a gunicorn error.** gunicorn 26 opens a control
  socket under `$HOME/.gunicorn/`. A container run as a user with no home
  directory logged "Control server error: Permission denied: '/.gunicorn'".
  Potato now turns the socket off. The server worked either way.
- **Containers left ten subsystems off.** Containers and every `potato deploy`
  target start the server through `create_app()`, which skipped chat support,
  MACE, active learning, the ICL labeler, diversity ordering, the embedding
  view, expertise routing, the directory watcher, agent sessions and OAuth.
  A deployed study with chat support showed the sidebar and answered 404.
  The default image now includes Authlib, so an OAuth study no longer exits
  at boot.

A test now checks that every tracked file under `potato/`, apart from design
notes, ships in the package.

### MySQL

- **The MySQL backend never turned on.** A swallowed circular import sent
  every MySQL config to the file backend. A missing driver or unreachable
  server now stops startup, and `pip install potato-annotation[mysql]`
  installs the driver.
- **Tools found no annotations on a MySQL study.** Export, Paper Mode,
  auto-export, model training, `potato repair`, annotation filtering, the
  admin data archive, `potato deploy pull` and backups read only the file
  backend. They now read the database. A MySQL study always pulls over
  HTTPS.
- **Backups restored over a live MySQL study on every boot.** Restore now
  runs only when both the output directory and the database are empty.
- **File-backend work is imported at boot.** A file study switched to
  MySQL, or a restored backup, used to leave its `user_state.json` files
  unread. Annotators the database does not hold are imported; the database
  copy wins when both exist.
- Offline tools now expand `${VAR}` in the database password, as the server
  does.

### Deployment and configuration

- VM providers show an update plan on re-run, refuse changes to settings
  they cannot change in place, and rewrite the systemd unit before
  restarting. Render mounts its disk at `/app`, refuses a free plan with a
  disk, and redeploys the new image, as Railway now does too. ECS destroy
  removes every parameter. Unknown prices show as "not estimated", not $0.
- `num_annotators_per_item: 0` means unlimited, `${secret}` references are
  substituted, the rooms schema validates, and `failure_action:
  repeat_training` restarts training as documented.
- Install hints in the AI endpoints, SAM and the sklearn trainer name
  extras that exist.

### Agreement statistics

59 fixes, each checked against a reference implementation (scipy, sklearn,
statsmodels, `krippendorff`, pycocotools, pygamma-agreement) or a
simulation with known truth.

- **An undefined coefficient is now reported as undefined, with a note,
  not 1.0.** This covers one label used throughout, nothing comparable, and
  a tied vote, in Fleiss and Cohen kappa, Paper Mode, span token kappa and
  adjudication.
- **MACE** scored pure spammers at about 0.35 competence; they now fit at
  about 0.01. It also misread multiselect, free-text and dict-written
  answers.
- **Krippendorff's ordinal alpha** used neither the ordinal nor the interval
  metric. It now matches the `krippendorff` package.
- **Results changed after a restart.** Geometry, rollout and span-gamma
  chance baselines followed per-process hash order. KS tests scored
  identical samples as different.
- **Pairwise means paired the wrong items** under uneven coverage for
  ordinal, continuous and ranking answers. `kendall_tau` correlated item
  names, not ranks; weighted kappa dropped unused scale points; Fleiss kappa
  depended on rater order.
- Hungarian matching applied its threshold after assignment, and keypoints, 2D cuboids and freeform shapes scored 0
  against themselves.
- IBWS left about 13% of items unshown per round,
  `plackett_luce` was Bradley-Terry, BWS Bradley-Terry counted each
  judgment twice, and gold auto-promotion promoted ties.

### Annotation data

- Readers of stored answers (adjudication, required follow-ups, attention
  checks, psychometrics, admin question stats, code co-occurrence) misread
  what the annotation page saves.
- The crowd tab counted no completed or in-progress workers, and time on
  task was always 0.
- Span offsets and labels with entities, tags or doubled spaces, and a
  cleared last checkbox, now survive the save and restore. Delimited data
  files keep cell text verbatim, and `data_sources` load the same items as
  `data_files`.
- Saved user-state fields, the IBWS round and attention-check blocks
  survive a restart.
- YOLO, Pascal VOC and CoNLL exports, filtering by prior annotation, and
  published survey keys are fixed.

### Point clouds

- **Clouds in map coordinates keep their precision.** A LAS file in UTM
  coordinates was drawn, and annotated, on a grid as coarse as 0.5 m.
  Potato now serves such clouds relative to a local origin and adds it back
  when saving, so annotations and exports stay in the file's coordinates.
  You don't need to re-centre files yourself.
- A dark point in a 16-bit LAS file is no longer shown near white.

## [2.10.1] - Deploy Dry Runs and Price Fixes

Fixes in `potato deploy` found after 2.10.0: dry runs that passed for deploys
`up` then refused, a wrong Jetstream2 flavor in the plan, `--demo` offered on
hosts where it cannot work, and two wrong prices.

```bash
pip install --upgrade potato-annotation
```

### Bug fixes

- **A dry run passed for a deploy that `up` refused.** Heroku or ECS without
  `--backup`, Render or Railway with no backup storage to upload the project
  to, and Fly with a project too large to send inline and no backup storage,
  all printed a clean plan and exited 0, then `up` failed. The plan and `up`
  now run the same check: both print `REFUSED: <reason>` and exit 2.
- **`--demo` was offered where it cannot work.** Render, Railway and ECS
  Express upload your project to the backup's storage, so they need
  `--backup hf` or `--backup s3` even for a disposable study. Their errors say
  so, and the D011 preflight warning offers `--demo` only for Heroku and
  HuggingFace.
- **`--cloud jetstream2` planned the wrong flavor.** The dry run showed
  `m1.small` while `up` created an `m3.small`. The Jetstream2 service-unit
  note no longer appears for other OpenStack clouds.
- **Two prices were wrong.** `potato deploy providers` and the docs said about
  $16/month for `aws-ec2` and about $7 for `fly`; the plans print $18.31 (the
  30 GB root disk adds $2.40) and $5.85. Both now say about $18 and about $6.
- **`backup: {enabled: false}` did not turn backup off** when the config still
  had a `huggingface_backup:` block. The new block wins.
- `potato deploy button` errors read "A aws button…" and mentioned Lightsail
  for every target. Each target has its own message.

### Documentation

- [Render](docs/deployment/deploy-render.md): the free-tier section suggested
  `--plan starter --volume-gb 1` without `--backup`, which Render deployments
  refuse. Both options now include a backup.
- [Backups](docs/deployment/deploy-backups.md) said every ephemeral host restarts
  daily. Only Heroku does; the page now gives when each host loses its disk.

## [2.10.0] - Eight Hosting Platforms, Backups and Text as Image

`potato deploy` gains eight hosting platforms: AWS (three ways), Heroku, Fly,
Railway, Hetzner, Vultr, Linode and OpenStack, including Jetstream2. Data on
hosts whose disk does not last is now backed up to a HuggingFace dataset or an
S3 bucket and restored when the server starts. A new install guide covers
running Potato on your own machine and in the cloud. Separately,
`text_as_image` shows each item's text as a picture, so annotators cannot copy
it into a chatbot.

```bash
pip install --upgrade potato-annotation
```

### Installing and deploying

[Installing and running Potato](docs/deployment/installation.md) is the new
starting point. It covers pip, source and Docker on your own machine, then
suggests a host for each situation:

| Situation | Command |
|---|---|
| Trying it out | `potato start config.yaml`, then `potato share` |
| You have an AWS account | `potato deploy up config.yaml --provider aws` (Lightsail, $12/month) |
| US researcher with an ACCESS allocation | `--provider openstack --cloud jetstream2` (no charge) |
| Cheapest VM | `--provider hetzner` |
| No server to look after | `--provider fly` or `--provider railway` |

#### New targets

- **AWS, three ways.** `--provider aws` creates a Lightsail instance: flat
  price, IPv4 included, and only `lightsail:*` permissions. `aws-ec2` is for
  accounts where Lightsail is turned off. `aws-ecs` runs the container on ECS
  Express Mode behind an AWS-managed HTTPS address. It costs more, requires a
  backup, and Potato makes deploys stop the old task before starting the new
  one, so two tasks do not write the same study. Credentials come from the
  usual AWS chain, SSO included.
  See [AWS](docs/deployment/deploy-aws.md).
- **Heroku.** One Basic dyno on the container stack. Heroku wipes the disk
  daily, so Potato refuses to deploy without `--backup` or `--demo`. See
  [Heroku](docs/deployment/deploy-heroku.md).
- **Fly** and **Railway**, each with a persistent volume. See
  [Fly](docs/deployment/deploy-fly.md) and [Railway](docs/deployment/deploy-railway.md).
- **Hetzner, Vultr and Linode.** VMs with a Let's Encrypt certificate for the
  IP address, as on DigitalOcean. See [VM providers](docs/deployment/deploy-vps.md).
- **OpenStack**, with a Jetstream2 preset. Jetstream2 gives the instance a DNS
  name, so it gets an ordinary certificate. Campus clouds and EGI work too.
  See [Jetstream2 and OpenStack](docs/deployment/deploy-openstack.md).

New extras: `deploy-aws` and `deploy-openstack`. The VM targets now share one
base, so DigitalOcean, Lightsail, EC2, Hetzner, Vultr, Linode and OpenStack
provision, update, pull and report logs the same way.

#### Deploy buttons

`potato deploy button config.yaml --target heroku|render|aws|railway` writes
the files for a "Deploy to Heroku", "Deploy to Render" or AWS "Launch Stack"
button into your repository and prints the README badge. Other people can then
run your task in their own accounts. No secrets are written. See
[Deploy buttons](docs/deployment/deploy-buttons.md).

### Backup and restore

A new `backup:` block mirrors the annotation output and snapshots of the
SQLite stores to a HuggingFace dataset, an S3-compatible bucket (S3, R2, B2),
or both. When the server starts with an empty task directory and the backup
holds data, it restores before loading anything, so annotators continue where
they left off after a restart. Pass `--backup hf`, `--backup s3` or
`--backup hf,s3` to `potato deploy up`. The old `huggingface_backup:` block is
read as a `backup:` block with one sink. See
[Backups](docs/deployment/deploy-backups.md).

### Text as image

`text_as_image: true` renders each item's text to a PNG on the server and
removes the words from the page, the embedded item record and the JSON
endpoints, so an annotator has nothing to select, copy or paste. It raises the
cost of the shortcut but does not remove it: an annotator can still retype the
text or run OCR on a screenshot. Potato refuses to start when the feature is
combined with a span scheme, Pocket Mode, Rooms, or audio and video text. See
[Text as Image](docs/advanced/text_as_image.md). (#169, Eyecatch3r)

### Bug fixes

- **Render deploys started without the project.** The service ran the bare
  image, which exited with "config file not found". The container now
  downloads the project at start, checks its sha256, and never overwrites
  collected data.
- **The HuggingFace backup only worked on HuggingFace Spaces.** On Render and
  DigitalOcean, `--hf-token` set a variable that nothing read.
- **The backup did nothing in the published image**, which did not include
  `huggingface_hub`. The image now installs the new `hosting` extra
  (`huggingface_hub`, `boto3`).
- **A restart on a host without a persistent disk lost earlier work.** The
  server started empty, and a returning annotator's new state overwrote the
  backed-up copy. Restore on start fixes this.
- **DigitalOcean with `--volume-gb` kept annotations on the root disk**, not
  on the volume. The output and the SQLite stores now live on `/data`.
- The Let's Encrypt contact email could not be set. Use `--acme-email`.
- The container can start as root and drops to the `potato` user, so hosts
  that mount root-owned volumes work.

### Compatibility

- Python 3.9 or later is now declared. A core dependency already required it,
  so 3.7 and 3.8 could not install; pip now says so before installing.

## [2.9.4] - Password Reset Fix and Phone Usability

A security fix for `/forgot-password`, which anyone could use to take over a
password account. Upgrade now if your server is reachable by people you do not
trust. This release also makes the annotate page usable on phones, adds
declared machine annotators, and fixes several reverse-proxy and deploy bugs.

### Security

- **`/forgot-password` gave a reset link to whoever asked**
  ([GHSA-43v4-43pw-4rp2](https://github.com/davidjurgens/potato/security/advisories/GHSA-43v4-43pw-4rp2)).
  The form needed no login. It created a reset token for any username
  submitted and showed the `/reset/<token>` link on the page, so anyone who
  could reach the server could take over any password account, admin-role
  accounts included. The form now creates no token and returns the same page
  for every username; that page tells the annotator to ask the
  administrator. Reset links come only from `POST /admin/create_reset_token` (admin key or RBAC
  admin) and the `potato reset-password` CLI. There is no setting to bring the
  old behaviour back: Potato sends no email, so it has no safe way to deliver a
  self-service link. Reported, with a patch, by HDEF (hdef-devteam).

### Phones

A sweep of 20 task types on an iPhone 13 found pages that fit on the screen but
were hard to use. On phones and other touch screens:

- The task scrolls with the page, not inside a box within it. That box came
  from the card height limit on image tasks and the 500px dialogue field.
- The header is two rows instead of three.
- The "desktop recommended" banner scrolls away instead of sticking, and shows
  only when a task has a scheme not known to work by touch (span linking still
  shows it).
- Radio and checkbox rows, Likert and semantic-differential buttons, ranking
  arrows, the slider and the image toolbar are at least 44px tall.
- Multirate becomes a list of labelled rows instead of a table cut off at the
  right edge.
- Likert end labels stay inside the card, keyboard-shortcut hints are hidden,
  and text inputs are at least 16px so iOS does not zoom in on focus.
- **Span highlighting works by touch.** Long-press to select text, and a
  "Highlight as" button appears at the bottom of the screen.
- A long task name no longer pushes the page wider than the screen.

Desktop is unchanged: size rules apply only to touch screens, layout rules only
to narrow windows. See "Phones without Pocket Mode" in
[Pocket Mode](docs/advanced/pocket_mode.md).

### Machine annotators

A study can list the raters that are programs (annotation tools, detectors,
LLMs) under a `machine_annotators` block. Before this they were either
pre-annotations in the item data, out of reach of agreement and adjudication,
or simulator users counted as people. With the declaration:

- `/admin/iaa` reports human–human, machine–machine and pooled agreement, with
  human-only headline figures; `/admin/api/agreement` and MACE leave machines
  out.
- Psychometrics can model tool ability, and adjudication can queue machine
  raters. Machine consensus never promotes gold on its own.
- csv, tsv, parquet, HuggingFace and publish-bundle exports gain
  `annotator_origin` and `annotator_origin_detail` columns when any record came
  from a machine; all-human studies export as before.
- `require_declaration` refuses writes from anyone neither declared nor on the
  roster.

See [Machine annotators](docs/advanced/machine_annotators.md) and the example in
`examples/advanced/machine-annotators/`.

### Bug fixes

- **Two studies on one host shared one session cookie.** Behind a reverse
  proxy serving `/app1` and `/app2`, logging in to one logged you out of the
  other. The cookie is now scoped to the URL prefix. Annotators do not need to
  clear cookies. (#172, Eyecatch3r)
- **Adjudication did not work behind a URL prefix.** Its API calls went to the
  bare host. Its header also lost the Logout button to a long task name, and
  the queue scrolled the page sideways below 768px.
- The phone-to-Pocket redirect, three redirects in Rooms and one on the
  codebook page dropped the URL prefix.
- **Redeploying to an existing HuggingFace Space failed with 402.**
  HuggingFace bills the create call even when the Space exists; `potato deploy
  up` now skips it for an existing Space.
- The nominal IAA report declared `percent_agreement` and `cohen_kappa` but
  emitted neither. Cohen's kappa is now computed per pair on shared items.
- The simulator CLI overwrote `user_count`, `strategy`, `parallel_users` and
  `output_dir` from its defaults, so a config file could not set them.
- On Windows, `docs/llms-full.txt` came out with every page twice (#173) and
  the config reference was written in the locale encoding (#174). Both from
  Eyecatch3r.

## [2.9.3] - AI Toolbar Fixes

Fixes two layout problems that 2.9.2 brought into the image and video AI
toolbar, and two edge cases in stylesheet caching.

### Bug fixes

- **The AI buttons ran off the side of the screen on phones.** 2.9.2 laid the
  button group out as a single row that could not wrap. At 390px, Review sat
  outside the card and tapping Hint scrolled the image sideways. The buttons
  wrap again.
- **An empty bar sat above the image on text-prompt pages.** That toolbar has
  no AI buttons, only suggestion controls and a loading indicator that start
  hidden, and 2.9.2 gave it a background and border. It is now hidden until
  one of them shows.
- **A byte range past the end of a stylesheet file was refused.** A stylesheet
  served with hashed references is longer than the file on disk, so a range
  starting between the two lengths got 416. It now gets the whole stylesheet
  with 200, as other ranges on a rewritten stylesheet already did.
- **A comment left open at the end of a stylesheet** had its `url()`
  references read as real ones. The comment now runs to the end of the file,
  as it does in the browser.

## [2.9.2] - Faster Navigation Between Items

Moving between items is faster: scripts and stylesheets stay cached, and Next
takes fewer round trips. The image and video AI panel works, and a text edit
made just before Next is saved.

### Changed

- **`chat_support.endpoint_type` accepts `openai_vision`, `anthropic_vision`
  and `ollama_vision`**, so chat can share a server and model with
  `ai_support` on an image task. The chat is still sent the instance text
  only, never the image.
- **Scripts and stylesheets are cached between instances.** Each one's URL now
  carries a hash of its contents and is served `immutable` with a one-year
  lifetime while the hash matches. Pages used to revalidate all ~40 of them on
  every Next, one round trip each. Fonts and `@import`ed stylesheets are
  covered too. An edited file gets a new hash, so it is never served stale.
  Static responses no longer carry the session cookie: a signed-in user's
  cookie is re-signed on every response, and the `Vary: Cookie` that came with
  it made browsers drop the cached files after a restart.
- **Next, Previous and go-to take fewer round trips.** The navigation request
  gets a short JSON reply instead of a full page that the browser discarded
  before loading the page again, and the 100 ms pause before loading is gone.
  The loading screen no longer waits for `/api/current_instance` or keyword
  highlights. Over a link with 80 ms round trips, Next on a radio-button
  task took about 2.6 s and now takes about 0.8 s.

### Bug fixes

- **Four feature bundles loaded on every page.** The PDF-link viewer, the
  web-agent recorder, the live coding-agent viewer and per-label visibility
  were detected by markers that also appear in the page template's own script
  tags or comments, so every task loaded them. The scan now ignores comments
  and script elements. An inline script that only looks an element up no
  longer counts as the element. The turn-annotation, multi-agent-discussion,
  audio-dialogue, run-tree and entity-linking scripts, which had no condition
  at all, now load only on pages that use them.
- **The image and video AI suggestion panel did nothing.**
  `visual_ai_assistant.js` re-declared `aiTextToSafeHtml`, which
  `ai_assistant_manager.js` already defines on every page, and that is a syntax
  error between two classic scripts, so the file never ran on an image or video
  project with AI support or text prompting. The panel also adopted the
  toolbar the server renders but not its tooltip container, so hints,
  classifications and errors were requested and then never shown, and the
  buttons had no styles.
- **Clearing a text box and pressing Next straight away kept the old text.**
  Text and number boxes update the answer after a one-second pause, and a save
  inside that second sent the value from before the edit. Every save now
  applies pending edits first.
- **Next went back to the same item on a page opened with `?instance_id=`.**
  The page reloaded its own URL after moving, and the parameter moved the
  annotator back.
- **A go-to value that is not a number returned a server error.** `/annotate`
  and `/go_to` now answer 400.
- **Span selection listeners could be bound twice.** The span manager retried
  initialization after one second if the first run had not finished, which
  over a slow connection it had not. The two runs attached the text-selection
  handlers twice.

## [2.9.1] - Chat and Gemini Fixes

Chat works again on six endpoint types, Gemini requests go through, and
OpenRouter requests can no longer hang.

### Upgrading

OpenRouter requests now time out after 30 seconds. A model that takes longer
used to succeed eventually; set `ai_config.timeout` for it.

### Bug fixes

- **Chat failed on six endpoint types.** `huggingface`, `gemini`,
  `openrouter`, `openai_vision`, `anthropic_vision` and `ollama_vision` had no
  chat method of their own. The shared fallback called their `query()` without
  the output format it requires, so every message failed before a request was
  sent and the annotator saw "Sorry, I encountered an error." Through
  `chat_support` this hit the first three; the coding-agent proxy and the
  simulator hit all six. It dates from the chat sidebar's first commit
  (81d252bf, 2026-03-09). Each endpoint now sends the conversation natively as
  plain text, with the system prompt where the provider expects it.
- **Every Gemini request failed.** `query()` passed `generation_config=` to
  google-genai's `generate_content`, which has no such parameter. It now
  passes `config=`, with the response schema as `response_json_schema`.
- **OpenRouter requests had no timeout**, so a stalled provider held the
  request open indefinitely. They now use `ai_config.timeout`, default 30
  seconds, as the other endpoints do.

## [2.9.0] - Importers, Local Transcription and Provenance

Potato can now import projects from brat, doccano, Prodigy, CoNLL and REFI-QDA,
and transcribe and diarize audio locally. Exports record whether an image shape
was drawn by a person, proposed by a model or imported, and which room a vote
was cast in.

Most of the release is bug fixes, listed in full below. Several change what a
config or request that worked under 2.8.2 does, so read **Upgrading** before you
install.

### Thanks

- **Aldo Costa ([@Eyecatch3r](https://github.com/Eyecatch3r))** sent two pull
  requests.
  [#168](https://github.com/davidjurgens/potato/pull/168) lets Potato run below
  a path prefix behind a reverse proxy. It covers static files, client-side
  fetch and media URLs, and every standalone page: admin, dashboards, session
  review and the legacy v1 pages.
  [#171](https://github.com/davidjurgens/potato/pull/171) fixed the
  dynamic-labels example reported in #170.
- **[@ruthenian8](https://github.com/ruthenian8)** reported
  [#170](https://github.com/davidjurgens/potato/issues/170): every checkbox in
  the `check-box-dynamic-labels` example rendered blank. The report traced it to
  the item's `labels` field colliding with `Item.labels` and proposed the fix.

### Upgrading

Run `potato validate --strict` on each config before upgrading. These changes
can make a working 2.8.2 study refuse to start or behave differently:

- **Duplicate scheme names in one phase are refused**, including two different
  types sharing a name. They used to share a single stored answer. The same name
  in different phases is still allowed.
- **`min_annotators_per_instance` is now an alias for the per-item cap.** Set on
  its own, items retire at that number. Set alongside a different
  `num_annotators_per_item` or `max_annotations_per_item`, the config is
  refused. `icl_labeling.example_selection.min_annotators_per_instance` is
  unaffected.
- **`require_fully_annotated: true` is enforced.** It was ignored. Schemes with
  `required: false` stay optional.
- **`/updateinstance` returns 400 when no key in the payload can be read**, such
  as the nested `{"schema": {"label": ...}}` shape, which stored nothing and
  answered 200. Any refused save now returns an HTTP error instead of 200.
- **A phase that fails to load aborts the boot** instead of being dropped.
- **CLI defaults no longer overwrite YAML.** `persist_sessions`, `customjs`,
  `customjs_hostname`, `verbose` and `very_verbose` from the config now take
  effect, and `persist_sessions: true` without a `secret_key` is refused.
- **The codebook force-locks for every `crowdsourcing.provider` except
  `expert`**, including unrecognised names and an empty value, and
  `search.annotator_claim` is refused alongside it.
- **Also refused now:**
  - `number` with min greater than max
  - a `constant_sum` minimum that cannot be met
  - `bws` without `bws_config`
  - `category_assignment: {dynamic: true}`
  - YAML booleans in a label list (`[Yes, No]`)
  - unknown `display_options` keys
  - an `event_annotation` label missing from its span schema
  - a malformed `ai_budget.prices`
  - an unbuildable `classifier` name
  - malformed automation rules
- **`--strict` also fails on:**
  - a second annotation phase, which is never served
  - undefined phase names
  - empty data directories
  - unreadable label colours
  - unknown `failure_handling` keys
  - gold `mode: training`
  - rooms or Pocket Mode misconfiguration
  - assignment keys that do nothing
  - top-level `llm_labeling`
- **Defaults that changed:**
  - Solo mode `timeout` now uses each endpoint's own default (30, 60 or 120
    seconds) instead of 60.
  - Sessions expire after 8 idle hours (`session_timeout_minutes`).
  - The Anthropic and Gemini default models are now `claude-haiku-4-5-20251001`
    and `gemini-2.5-flash`.
  - `select`, `range_slider` and `ranking` start unanswered.
  - Markdown in `annotation_instructions` is rendered and sanitized.
- **Recorded data that changed:**
  - `min_response_time` is measured on the server.
  - Pocket Mode likert answers store `3`, not `scale_3`.
  - Span offsets are code points, not UTF-16 units. This matters only for text
    with emoji or other characters outside the Basic Multilingual Plane.
  - Agreement values for set-valued, order-valued, matrix and labelled ordinal
    schemes change and should be recomputed.
  - Registrations are stored, salted and hashed. A username that owns
    annotations but is not in the roster is refused.

### New features

**Import and export**

- Importers for brat, doccano, Prodigy, CoNLL-2003/CoNLL-U and REFI-QDA
  `.qdpx`, and a `.qdpx` exporter. Offsets follow the QDPX spec's inclusive-end
  convention, and `flatten_subcodes` handles ATLAS.ti's single subcode level.
- Provenance in exports:
  - **Rooms:** votes cast in a multiplayer room carry the room, role, initial
    vote, whether it changed after the reveal and the voter count, as `_room` in
    JSON and `{schema}._room_id` / `{schema}._room` in tabular exports.
  - **Image shapes:** each shape records whether a person drew it or a model
    proposed it (`source`, `ai_model`, `confidence`, `edited`, `carried_over`,
    `import_format`).
  - **Confidence:** COCO, MOT, OpenImages and KITTI confidence all land on one
    top-level `confidence` key.
- Span exports:
  - csv, jsonl and parquet include the covered text.
  - `spans.parquet` adds `target_field`, `title`, `span_id`, `format_coords`,
    `additional_parts` and three `kb_*` columns, and warns about any stored key
    with no column.
- `potato export --format adjudication`, and an "adopt an answer" adjudication
  control for every schema type (only radio and likert had one).

**Audio, video and transcripts**

- Local transcription and speaker diarization with faster-whisper and
  sherpa-onnx, no PyTorch and no Hugging Face token. Install
  `potato-annotation[transcribe]`, then run
  `potato transcripts <dir> --transcribe --diarize --num-speakers N -o out.json`.
  `--asr-no-vad` turns off voice-activity detection, which can drop quiet
  speech.
- Per-segment questions for audio and video: `segment_schemes` renders any
  annotation type inside a segment (it was accepted and ignored). See
  `examples/audio/segment-questions/`.

**Agreement, quality and assignment**

- Agreement over time, joined against codebook revisions, with a re-calibration
  trigger on `/admin/iaa`.
- Option order is shuffled from a fixed seed, so a reload no longer reshuffles
  it, and presentation order is recorded whether or not randomisation is on.
- A model-output review mode that includes the empty-prediction slice, so
  recall can be computed.
- Near-duplicate detection for consecutive video frames.
- `/admin/api/mace/overview` returns a `reliability` block per schema, warning
  about too few items, label skew and constant-response annotators.
- Expertise scores persist to `expertise_scores.json`, and
  `GET /admin/api/expertise` shows the counts behind each score.
- `/admin/api/overview` reports items that collected more annotations than
  their cap.
- The page an annotator sees when there is no work names the cause (no data,
  zero quota, not in a batch group, no qualifying category, or the study is
  full) and tells them what to report.

**AI and model assistance**

- Cost estimates and a spend cap (`ai_budget.cap_usd`) that refuses to start a
  run instead of stopping it halfway.
- `ai_budget.prices` sets per-model rates in the config, so a new model can be
  priced without waiting for a release.
- `pre_annotation.predictions_file` works, taking an `{id: predictions}`
  mapping or a list of records.
- `ai_support` records `final_annotation`, what the annotator actually saved,
  and `pre_annotation_seeds` records what the model answered first, so
  acceptance rates can be measured from your own data.
- `ai_support.image_key` / `item_properties.image_key` send an item's image
  together with its text to a vision endpoint, and vision requests report
  `image_attached`.
- Judge calibration results at `/judge_calibration/results`, and position-swap
  consistency on the judge eval card.
- AI rationales render markdown.

**Annotation interface**

- `card_sort` works without a mouse: pick up a card with Enter or a tap, drop it
  on a focused group, or press a number key. Moves are announced to screen
  readers.
- `tree_annotation` renders any annotation type inside a node.
- `gallery` plays video.
- `spreadsheet` accepts `header_row: true` for list-of-lists data.
- `resizable`, `max_height` and `min_height` work on every display type, and
  lengths accept `400`, `"400px"`, `"50vh"` or `calc()`.
- `text.collapsed_by_default` and `dialogue.max_height` are implemented.
- Markdown renders in `annotation_instructions`, and codebook markdown supports
  images.
- With `codebook: true`, each label's `color` and `description` seed its code,
  and the annotation-page tray shows each code's definition.
- `keyword_highlights_file` reads CSV/TSV with a header, one-per-line, JSON,
  JSONL and YAML.
- `live_coding_agent` accepts `task_field` to seed its task box from an item
  field.
- Training questions accept `category`, `categories` or the configured
  `category_key`.

**Deployment and tooling**

- Reverse-proxy and path-prefix support on every page (#168, Aldo Costa).
- `potato --version` reports the source and installed versions separately,
  names an editable install, and flags a directory shadowing the package.
- The README points Claude Code, Codex and Cursor users at the
  [potato-skill](https://github.com/davidjurgens/potato-skill) plugin.

### Bug fixes

**Saving and annotation widgets**

- A `select` preselected its first label, so walking past an item stored it,
  and `required` on a select could never fail.
- Chrome carried a select's choice over to the next item and saved it there.
- Returning to a ranked item replaced the saved ranking with the config order,
  and an unranked item showed the previous item's order.
- `constant_sum` let annotators advance under the total, and `soft_label` could
  store 160/100 when `min_per_label` blocked redistribution.
- `range_slider` drew a default range it never stored.
- An answered required slider blocked Next after navigating back.
- Survey pages did not restore slider or ranking answers, so resubmitting could
  overwrite the stored answer with the default.
- `triage` buttons sat off the card and could not be clicked.
- `tree_annotation` stored nothing under any configuration.
- `conjoint`:
  - with `profiles_field` and no `attributes`, it drew three blank cards
  - it padded short profile sets with a selectable blank option and dropped
    extra profiles
- `pairwise` showed no candidates from `items_key` or a `{left, right}` pair,
  hid the question text with `items_key`, and wrapped cells onto two lines.
- `event_annotation` arcs were invisible under `instance_display`, and every
  trigger showed as "?".
- One click satisfied `required` on `agent_scorecard`, `failure_attribution`,
  `consensus_tracking` and `context_attribution`. The message now names what is
  missing.
- `handoff_review` stored an unrated handoff as `quality: 0` on a 1–5 scale.
- `tool_contention` asked about an agent overlapping with itself.
- A save the server refused returned 200, so the page treated it as saved, and
  the session-timeout check never ran.
- `/updateinstance` kept only the schema half of a `schema:label` key, losing
  answers posted as `{"s:Yes": "on"}`.
- The error panel's Retry rebuilt the form from the original render, blanking
  saved answers.
- `option_randomization` and `dynamic_options` did nothing on multiselect.
- Option order reshuffled on every server restart.
- Fourteen schema types ignored their `layout:` block, and `layout.breakpoints`
  had no effect on `layout.groups`.
- The progress counter:
  - read N/N for every annotator after the first
  - went past its total when QC items were injected
  - showed on the post-study page
- A data column named `labels`, `span_annotations`, `metadata` or `item_data`
  rendered blank in templates (#170, reported by @ruthenian8, fixed by Aldo
  Costa in #171).
- Accessibility:
  - navbar status pills failed contrast
  - bold terms in `<legend>` text were invisible
  - the taxonomy tree's expand control was unreachable by keyboard
  - memo and codebook panels opened over the Next button

**Spans and keyword highlights**

- Span offsets were sent as UTF-16 units, so one emoji shifted every later span
  in the export.
- A selection starting at the end of an existing span, or ending at the start
  of one, was refused, so partly overlapping spans could not be made.
- A span on the last paragraph of a `document` field was not recorded, and
  restored spans came back shifted.
- With several span schemes, spans were saved under the wrong scheme.
- Spans on a `dialogue` field exported with empty text, and exported shifted
  when `show_turn_numbers` was written directly on the field. Written that way,
  `show_turn_numbers` also did nothing.
- Inline label `color` never reached the browser, and `rgb(...)` colours
  rendered as `rgbrgb(...)`.
- Coreference mentions could not be selected and chains were never saved. When
  saved, chains took the first entity type rather than the mentions' label.
- `span_link`'s Link Builder showed another task's labels.
- `pre_annotation` ignored span schemes, and a categorical prelabel carrying a
  confidence value crashed the annotation page.
- Keyword highlights never drew on `instance_display` pages, scanned only
  `text_key`, and a hex colour in the first CSV column made the row read as a
  comment.

**Agreement**

- `/admin/api/agreement` never produced a number. It also compared stored
  values instead of label names, so every categorical schema showed perfect
  agreement.
- Multiselect agreement crashed when annotators ticked different numbers of
  boxes, and one multiselect annotator counted as two.
- Set- and order-valued types reported agreement of 1.0 whatever was chosen.
- Ordinal measures ranked word labels alphabetically, so a labelled likert's
  ordinal alpha was really nominal.
- `mean_jaccard` paired annotators by position, so a skipped item misaligned
  everything after it.
- Matrix types reported `n_annotators: 0`, and `constant_sum` and `soft_label`
  scored only their first option.
- Two empty geometry answers scored as perfect agreement.
- Detection AP scored an exact match as 0.0.
- Annotators who had finished failed to load at the next boot, emptying
  agreement, the adjudication queue and the per-item cap.
- Annotations written over MCP never counted toward agreement, progress or the
  cap.

**Assignment**

- The second annotator on a two-per-item study was sent to the done page, and
  every answer they then gave was lost.
- The disagreement score was always 0, so `max_diversity` never prioritised
  anything and `adaptive_boost` never fired.
- A watched data directory gave annotators a completion code while unassigned
  items waited.
- Expertise routing compared form markers instead of labels, so every
  annotator agreed.
- Uncertainty sampling (and Badge, BALD and hybrid) threw on every run and
  scored everything 0.5, and `classifier: {name: logistic}` trained the
  fallback.
- `category_assignment: {dynamic: true}` crashed the server at boot, and
  training questions written with `categories` were uncategorized.
- New warnings for settings that do nothing: a `per_annotator_quota.default`
  that makes `max_annotations_per_user` unreachable, batch groups outside
  `assignment_strategy: batch`, and `category_based` with no training block.

**Quality control and training**

- `min_response_time` trusted the time the client reported, and could never
  fire because it measured network latency. It is now measured on the server.
- The save on Next erased `min_response_time` violations.
- Attention checks failed every answer posted as `{"schema:Label": "on"}`.
  Labels were split on the first colon, so `schema:::label` answers failed too.
- Two annotators giving opposite answers could promote an item to gold as
  "unanimous".
- Gold feedback was never shown, `accuracy.min_threshold` was checked only when
  feedback was on, and changing an answer on a gold item counted as extra gold
  items.
- QC results were lost on restart, so annotators blocked for failing QC were
  let back in.
- An undefined phase at the start of `phases.order` made every request fail.
- `failure_action: move_to_done` told a failed annotator they had completed the
  task and gave them the completion code, and training results were never saved
  after grading.
- Pocket Mode never received attention checks or gold items.

**Pocket Mode**

- A size-based likert stored `scale_3` instead of `3`, and `min_label` and
  `max_label` were not shown.
- Saves carried no response time, a refused save retried forever, and the done
  screen said "all caught up" with saves still queued.
- Text schemes were treated as desktop-only.

**Export and import**

- COCO dropped images an annotator reviewed and left empty (confirmed negative
  examples).
- `--seed-user` imports skipped items with no annotations.
- CV exports:
  - ignored `source_field`, putting every box at the origin
  - wrote `width: 0, height: 0` in COCO and ten other exporters
  - exported EXIF-rotated JPEGs on swapped axes
  - did not report items missing from the output
- Parquet:
  - exported a labelled likert as an all-null column
  - exported textboxes as a Python dict
  - aborted on a mixed numeric/text scale
  - ignored `export_include_phase_data`
  - dropped any column missing from the first row
- `quotation_report` exported empty columns, codebook export missed codes added
  at `/codebook`, and arena preferences could not become DPO pairs.
- `coding_eval` said "Export successful!" over an empty directory.
- The adjudication exporter could read another project's decisions.
- The transcription cache ignored model settings and duplicated items, and an
  empty diarization options dict skipped diarization.

**AI and model assistance**

- A truncated reply was reported only for OpenAI. On other providers a cut-off
  structured reply showed "No rationales available", the same as a dead
  endpoint.
- A vision request with no image attached ran as text-only without a warning.
- A model's refusal or negation highlighted the "No" label as a suggestion, and
  suggestions that match no label are now dropped.
- AI suggestions were about the wrong item under every assignment strategy
  except `fixed_order`.
- The LLM judge was sent the item id instead of its text.
- Model hint text was inserted unescaped in text, image and video studies.
- The spend table charged a whole projected batch when a run stopped early,
  blocking later runs.
- The price table was checked against vendor pages on 2026-09-05. Opus was
  priced three times too high, `gpt-4.1-nano` at twenty times its rate, and the
  Anthropic and Gemini default models were unpriced, so `cap_usd` did not bind
  them. A price taken from a model-family row now says so.
- `image_key` pointing at local media was refused, and vision prompts left out
  the item's text.
- A judge eval card with no data said "trustworthy".
- An agent reply with a string `action` killed the agent thread, and
  `live_agent` did not seed its starting URL from the item.

**Security and access**

- `crowdsourcing.provider`, the documented spelling, did not lock the codebook,
  so crowd workers could edit it. An empty provider value also left it open.
  `login.type: url_direct` with an open codebook now warns.
- Sign-ups were never saved under the default in-memory config, so after a
  restart anyone could claim an existing username with any password.
- `document` display fields ran raw HTML from the corpus.
- `show_annotator_names: false` still sent annotator emails through the API.
- A room's export revealed other members' votes during the blind phase.
- `annotation_instructions` are sanitized, and `javascript:` URLs in codebook
  images are refused.
- A request with a wrong admin key created the admin key file.
- A task name containing `/` crashed the boot and could write outside the
  generated-templates directory.

**Images and media**

- The image canvas was about 104px taller than its box, so the bottom of every
  image was unreachable, and Fit always returned 100%.
- With `tools: [brush]` alone, the brush could not paint.
- `source_field` did nothing without an `instance_display` block for audio,
  image and video.
- `image_annotation` did not find images in `instance_display` fields.
- `gui_trajectory` with `coord_space: pixels` drew no marker.
- `audio_dialogue` played the wrong recording when each utterance had its own
  file. The shared player is now removed in that case.
- `.m4a` and `.flac` were served with types Chrome rejects, and `Accept-Ranges`
  was never sent.
- `gallery` entries written as `{url: ...}` and `web_agent_trace` screenshots
  ignored `media_directory`.
- Waveforms for `/media/...` URLs always fell back to browser decoding.

**Displays**

- Dicts and lists showed as Python syntax in 17 of 24 displays.
- Trace displays dropped `{role, content}` turns and showed tool output as the
  final answer. `process_reward` printed raw JSON, and `cot_segmentation`
  labelled every step "Observation".
- `spreadsheet` dropped columns that first appear after row 0.
- `max_height: "220px"` became `220pxpx`.
- The default PDF display showed an empty box, and Plotly loaded from a CDN, so
  the admin plot failed on an air-gapped install. It is now vendored.
- A null or numeric text crashed the boot.
- The display registry hid 44 working options, including `speaker_key`.
- `failure_attribution` and `agent_scorecard` left out agents seen in the data.
- Demographics instruments used a nonexistent type and could not load.

**Data loading and ingestion**

- The directory watcher could not parse pretty-printed JSON arrays, and search
  was not reindexed after startup.
- A `data_directory` with nothing loadable booted an empty study without a
  warning.
- Automation rules never ran on the loaded corpus.
- `trace_ingestion` rejected its documented `X-API-Key`.

**Codebook**

- "Paste markdown" threw away the pasted text when the target section was
  empty.
- The tray showed stale definitions and collapsed the code list to one row.
- `/admin/catalog/api/search` ignored `k`.

**Adjudication**

- `require_notes_on_override` and `require_confidence` were never enforced, and
  confidence defaulted to "medium".
- Composite schemes all scored 1.0 agreement and never reached the adjudicator.
- Types other than radio and likert showed "Form not available".

**Multiplayer rooms**

- `rooms.enabled: true` with no votable scheme validated, then `/rooms` returned
  404.

**Solo mode**

- `timeout: 60` could not be set; writing it gave the endpoint's default.
- An empty low-confidence pool absorbed `low_confidence_weight` without a
  warning.
- `InstanceSelector.configure()` turned off the `llm_predicted` pool.

**Reverse proxy**

- The login form, `/done`, `/logout`, `/pocket`, the password-reset forms and
  admin redirects ignored the path prefix, and media `poster`, `srcset` and
  `track` URLs were not prefixed.

**MCP and coding agent**

- `submit_annotation` stored the widget type as the label and wrote into
  consent pages.
- The audit log recorded attempts rather than outcomes, and live tools
  published no argument schemas.
- Coding-agent containers leaked on Stop and on SIGTERM, and the SIGTERM
  handler never installed on a live server.
- `agent_proxy` with `enabled: false` still loaded, and it ignored `ai_config`.

**Config validation**

- `labels: [Yes, No]`, which YAML reads as booleans, passed `--strict`.
- A phase that failed to build was dropped without a message, and `validate`
  did not check instrument questions.
- An empty `annotation_schemes:` crashed validation.
- `ui_language: en` failed `--strict`, and `potato validate` now runs the
  server's path checks.
- The packaged config schema lagged behind the one in `docs/`.

**[Full Release Notes →](docs/releasenotes/v2.9.0.md)**

---

## [2.8.2] - The Fixes 2.8.1 Said It Had

**2.8.1 did not contain the SSRF or debug-mode fixes its release notes and
advisories claimed.** The code was never written; the release notes were. If you
upgraded to 2.8.1 for either of those, you were not protected. Upgrade to 2.8.2.

The RCE fix (the agent sandbox), the admin config read authorization and the
trace-ingestion webhook fix were real in 2.8.1 and are unchanged here.

**Unauthenticated SSRF, now actually fixed.** `/api/audio/proxy`,
`/api/waveform/generate`, `/api/video/waveform/generate` and
`/api/video/metadata` require a login, and every caller-supplied URL goes
through one shared guard. It resolves the host and refuses loopback, private,
link-local, reserved, multicast, CGNAT and cloud-metadata addresses; rejects a
host that resolves to any blocked address, since a mixed answer is a rebinding
primitive; connects to the address it validated rather than re-resolving the
name; re-validates every redirect hop; and caps the response. It fails closed on
a name that will not resolve, where the old `web_proxy` validator allowed it.
The proxy no longer sends `Access-Control-Allow-Origin: *`. Local paths handed
to waveform generation resolve inside `task_dir`, closing a file-existence
oracle.

**Debug mode, now actually hardened.** The admin bypass applies only on a
loopback bind. The server refuses to start with `debug: true` on any other
interface unless `POTATO_ALLOW_REMOTE_DEBUG=1` is set. The Werkzeug interactive
debugger is never served off loopback, override or not. The admin dashboard
echoes the admin key only to a caller who already presented it, so the debug
bypass and RBAC roles no longer disclose it. Local debugging on 127.0.0.1 is
unchanged.

Also: `potato preview` binds its throwaway server to loopback.

**[Full Release Notes →](docs/releasenotes/v2.8.2.md)**

---

## [2.8.1] - Security Fixes (partly incomplete — see 2.8.2)

> **Correction:** this entry claimed five fixes. Two of them, the SSRF and the
> debug-mode hardening, were not in the release. They shipped in 2.8.2. The
> descriptions below are left as published, with this note, rather than
> rewritten.

Closes three security issues, and claimed two more that were not included.

**Unauthenticated SSRF** through `/api/audio/proxy` and the two waveform
endpoints, which fetched any URL a caller supplied and, for the proxy, returned
the body, reaching cloud metadata services, internal APIs and anything else on
the host's network. All four now require a login and share one URL guard that
blocks private and metadata addresses, pins the resolved address against DNS
rebinding, and re-checks redirects.

**Unauthenticated remote code execution** through the live coding agent, whose
routes had no login check at all and whose replay endpoint executed
caller-supplied tool calls with `shell=True` on the host. The sandbox meant to
contain this did not: `sandbox_mode: docker` was never implemented and silently
fell back to no isolation, and the default `worktree` is a git worktree on the
same host as the same user. Rebuilt as a ladder that never falls back and checks at startup:
`container` (Docker or Podman, no network, read-only root, unprivileged,
optionally gVisor or Kata), `bubblewrap`, or `trusted` with an explicit
acknowledgement.

**Admin config readable without the admin key**: the endpoint authorized its
write branch and not its read branch. Found because the test harness had been
exercising the debug bypass rather than the real check.

**Trace-ingestion webhook accepted everyone** when no `api_key` was configured,
so enabling the feature disabled its authentication. Now fails closed.

**Debug mode on a reachable interface** no longer grants admin, no longer puts
the admin key in the rendered HTML, and no longer hands Flask's interactive
debugger to a non-loopback bind.

**Breaking:** `sandbox_mode` defaults to `container`, and `worktree`/`direct`
map to `trusted` and require `acknowledge_untrusted_code_execution: true`.
Existing live-coding-agent configs will not start until they choose a rung.
`output_annotation_format` is deprecated in favour of `export_annotation_format`
and folds automatically.

Also: server-side sidebar gating, quality-control items no longer eating an
annotator's quota, a required-but-hidden scheme no longer blocking saving,
sixteen schema types landing in their configured `layout.groups` group, an MCP
server and browser-backed `potato preview --screenshot`, and
`potato deploy local` / `potato deploy share`.

**[Full Release Notes →](docs/releasenotes/v2.8.1.md)**

---

## [2.8.0] - Vision, and the Statistics to Check It

Potato's image, video, 3D, embodied and world-model surfaces were rebuilt from a
thin layer over the text machinery into the main body of the tool, and the
agreement statistics were extended to cover them. **Chance-corrected agreement
over geometry and over time** — detection, localization, classification, a
geometry scale reported as σ and a KS test, STAPLE for latent mask consensus, and
temporal boundary agreement reported as a tolerance sweep rather than at one
threshold. This also fixed adjudication, which compared annotation *keys* and so
scored every image pair at 1.0: two annotators who agreed on nothing looked
unanimous and no image was ever routed for review.

Everything under it: five new geometry primitives (`polyline`, `keypoint_set`,
`ellipse`, `cuboid_2d`, `tubelet`) plus instance-keyed masks; **interactive
segmentation in the browser** with vendored ONNX Runtime Web, so a default
install segments with no GPU and no network; **text prompting** via Grounding
DINO and **SAM 2 video mask propagation** (measured at 0.974–0.979 IoU per frame
with no decay), behind a single model zoo; **deep zoom** with masks at the
source's full resolution; 15 importers and 29 exporters with a format matrix a
test keeps honest; media ingest for TIFF, HEIC, RAW, HEVC and ProRes; **point
clouds** with octree LOD, calibration and 2D projection, **depth maps**, and
orthographic slab views; **embodied episodes** (LeRobot v2, RLDS,
HDF5); **world-model rollout evaluation** with break-point agreement; and **VLM
grounding, pointing and region captioning**.

Also: threaded conversation rendering and ConvoKit import/export both ways;
opt-in keystroke logging with composed/transcribed/pasted detection; live
database ingestion ([#166](https://github.com/davidjurgens/potato/issues/166));
machine-checkable config and OpenAPI specs generated from the registries, with CI
failing on drift; the admin Instances tab de-quadratified (15.1 s → 23 ms at
2,000 items) with two columns that had never worked; every frontend asset
vendored, closing an offline break and a per-page-load IP leak to Google; and the
packaging fix from [#164](https://github.com/davidjurgens/potato/pull/164) —
**wheels from 2.7.1 and earlier were missing every template in a subdirectory**,
breaking solo mode, the admin pages, judge calibration and the corpus map for
anyone who installed from PyPI.

Single-select schemas no longer persist every value clicked
([#167](https://github.com/davidjurgens/potato/issues/167)), with
`potato repair-annotations` for already-corrupted state.

**Breaking:** image annotation keyboard shortcuts now follow V7 conventions by
default. Set `keybinding_profile: legacy` to keep the old table.

**[Full Release Notes →](docs/releasenotes/v2.8.0.md)**

---

## [2.7.1] - Transcripts In, Without the Reformatting

Direct support for speech that was transcribed elsewhere: **21 transcript and subtitle input formats** (up from 6) spanning ASR output (Whisper, WhisperX, whisper.cpp, Whisper TSV, AWS Transcribe, Deepgram, AssemblyAI, Rev.ai, SPoRC), subtitles and captions (SRT, WebVTT, ASS/SSA, TTML/DFXP, YouTube json3 and srv1/srv2/srv3), and forced-alignment import (CTM, Praat TextGrid, ELAN EAF — so tiered annotations now round-trip). Transcripts can live in **sidecar files** beside the media instead of being inlined into the data file, a `potato transcripts` CLI converts a directory of ASR output into a ready-to-annotate data file, and all four transcript-consuming schemas share one format vocabulary. Word-level timings and confidence are preserved. New reference and guide pages, plus a six-format example. Pure stdlib, no new dependencies, fully back-compatible. Also fixes a `user_input()` ReferenceError thrown by the instance-jump input in the base templates.

**[Full Release Notes →](docs/releasenotes/v2.7.1.md)**

---

## [2.7.0] - Seven New Ways to Annotate

The largest release yet: seven opt-in features built around the idea that an annotation tool should measure *how* judgments come to be, not just collect them — Psychometrics (live IRT, labels with error bars), Multiplayer Rooms (instrumented norming sessions), Boundary Lab (counterfactual probes), Truth Serum (surprisingly-popular scoring), Think-Aloud Mode (local voice rationales), Paper Mode (methods section from your data), and Pocket Mode (phone annotation). None requires an LLM. Plus cross-document event annotation, turn-level annotation, CoT process-reward labeling, PDF cross-page linking, a living-document codebook, RBAC roles with per-cohort schemas, localized dashboards in 10 languages, an ACL 2026 demo-track paper with `CITATION.cff`, and a much lighter core install (lazy AI SDK imports).

**[Full Release Notes →](docs/releasenotes/v2.7.0.md)**

---

## [2.6.2] - Agent-Evaluation Differentiation + Multi-Agent & Multimodal Annotation

13 new annotation schemas pushing Potato beyond parity with LangSmith/LabelBox: multi-agent team annotation (clickable `agent_interaction_graph`, `failure_attribution`, `handoff_review`, `agent_scorecard`, `tool_contention`, `emergent_behavior`) and multimodal-agent annotation (`gui_trajectory`, `voice_interaction`, `temporal_grounding`, `speech_transcript`, `multimodal_reasoning`, `tool_call_review`, `table_grid`). Plus new evaluators (`rubric_dag`, `rag_triad`, `agent_as_judge`), judge bias/robustness eval cards (verbosity, position-swap, ECE), statistical rigor (bootstrap CIs, Wilson intervals, paired significance, Dawid–Skene), an Elo/Bradley–Terry model arena with DPO export, failure-mode discovery, LLM-cheating detection, perspectivist export, and reward/active-sampling/metric-induction/prompt-optimization. Fixes to `agent_interaction_graph`, `trajectory_eval`, and `table_grid`, plus an example-integrity guard. 53 schema types total.

**[Full Release Notes →](docs/releasenotes/v2.6.2.md)**

---

## [2.6.1] - Agentic Evaluation Suite (G1–G10)

A full agent-evaluation loop on top of the annotation core: programmatic evaluators (`potato.evaluators`), versioned datasets & experiments, the `potato_trace` tracing SDK with OpenTelemetry export, an automation-rules engine, a CI pytest plugin with threshold gating, automated judge calibration with span/free-text judging, `eval_trace` span annotation, semantic curation (Catalog), and a provider-agnostic multi-model arena — capture → automate → curate → evaluate → gate → calibrate.

**[Full Release Notes →](docs/releasenotes/v2.6.1.md)**

---

## [2.6.0] - QDA Mode, LLM-as-Judge Calibration & Trajectory Editing

Interactive Qualitative Data Analysis (QDA) Mode (universal persistence, memos, FTS5 search, a living codebook with cases, in-vivo coding, and retroactive curation), an LLM-as-judge calibration/alignment workflow with a signal-based triage queue, `trajectory_edit`/`trajectory_correction` schemas for SFT/DPO data, the `eval_trace` three-pane display, relicensing to GPL-3.0-or-later, and a large robustness wave (F-022–F-051).

**[Full Release Notes →](docs/releasenotes/v2.6.0.md)**

---

## [2.5.0] - Qualitative-Coding Wave

Cohen's and Fleiss' kappa for inter-annotator agreement, `codebook` and `quotation_report` exporters, and code co-occurrence/crosstab admin analytics endpoints.

**[Full Release Notes →](docs/releasenotes/v2.5.0.md)**

---

## [2.4.5] - Validated Refinement, Config Validator & Stability

Pluggable validated-refinement framework for solo-mode guideline improvement, a config-validator CLI, a path-traversal security fix (GHSA-q9m2-fhv9-3jcf), documentation reorganization, and a broad set of navigation, Prolific, and solo-mode fixes.

**[Full Release Notes →](docs/releasenotes/v2.4.5.md)**

---

## [2.4.4] - Span Annotation Fixes & UX Improvements

Fixed span overlay misalignment (overlays rendering on wrong line of text), text-node offset pollution from overlay labels, and fragile indexOf-based positioning. Added auto-selection of single span labels on page load.

**[Full Release Notes →](docs/releasenotes/v2.4.4.md)**

---

## [2.4.3] - Coding Agent Annotation, Localization & Stability

Live coding agent mode with 3 backends and checkpoint/rollback, 15 new schema types, expanded localization with RTL support, modernized CLI, auto-export, and numerous bug fixes.

**[Full Release Notes →](docs/releasenotes/v2.4.3.md)**

---

## [2.4.1] - Bug Fixes

Fixed non-annotation pages stuck on loading screen and solo mode stability improvements.

**[Full Release Notes →](docs/releasenotes/v2.4.1.md)**

---

## [2.4.0] - Agent Evaluation, AI-Assisted Annotation & Enterprise Integration

Web agent annotation, live agent evaluation, LLM chat sidebar, advanced active learning, webhook system, HuggingFace ecosystem integration, LangChain callback handler, SSO/OAuth, and 200+ new tests.

**[Full Release Notes →](docs/releasenotes/v2.4.0.md)**

---

## [2.3.0] - Solo Mode, Agent Workflows & Security Hardening

Solo annotation mode with cascaded confidence escalation, agentic workflow evaluation with 6 trace converters, SSO/OAuth authentication, Parquet export, 12 critical security fixes, and 85 solo mode tests.

**[Full Release Notes →](docs/releasenotes/v2.3.0.md)**

---

## [2.2.0] - Comprehensive Annotation & Export Platform

9 new annotation schemas, MACE annotator competence estimation, diversity ordering, pluggable export system with 8 formats, extended remote data sources, standard survey instruments, and annotation navigation.

**[Full Release Notes →](docs/releasenotes/v2.2.0.md)**

---

## [2.1.0] - Adjudication & Multi-Modal Annotation

Complete adjudication workflow, flexible instance display system, multi-field span annotation, span linking, and visual AI support.

**[Full Release Notes →](docs/releasenotes/v2.1.0.md)**

---

## [2.0.0] - Backend Refactor

Major architectural overhaul with new state management, AI support, active learning, training phase, database backend, enhanced admin dashboard, and security enhancements.

**[Full Release Notes →](docs/releasenotes/v2.0.0.md)**

---

## Migration

See [MIGRATION.md](MIGRATION.md) for detailed instructions on upgrading from v1.x to v2.0.0.

## New Features Guide

See the [v2.0.0 release notes](docs/releasenotes/v2.0.0.md) for detailed documentation on new features.
