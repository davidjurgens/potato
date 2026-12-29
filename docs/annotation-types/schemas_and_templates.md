# Annotation Schemas and Templates

`potato` supports multiple annotation schema types that can be configured in the `"annotation_schemes"` field of your YAML configuration file. Each schema defines how annotators interact with your data and what types of responses they can provide.

## Screenshot Gallery

Below are examples of the different annotation schema types available in Potato:

| Radio Buttons | Checkbox / Multi-select | Likert Scale |
|:---:|:---:|:---:|
| ![Radio](../img/screenshots/radio_annotation.png) | ![Checkbox](../img/screenshots/checkbox_annotation.png) | ![Likert](../img/screenshots/likert_annotation.png) |

| Slider | Text Input | Span Annotation |
|:---:|:---:|:---:|
| ![Slider](../img/screenshots/slider_annotation.png) | ![Textbox](../img/screenshots/textbox_annotation.png) | ![Span](../img/screenshots/span_annotation.png) |

| Multi-rate Matrix | Pairwise Comparison | Best-Worst Scaling |
|:---:|:---:|:---:|
| ![Multirate](../img/screenshots/multirate_annotation.png) | ![Pairwise](../img/screenshots/pairwise_annotation.png) | ![Best-Worst](../img/screenshots/best_worst_annotation.png) |

| Image Annotation | Audio Annotation | Video Annotation |
|:---:|:---:|:---:|
| ![Image](../img/screenshots/image_annotation_annotation.png) | ![Audio](../img/screenshots/audio_annotation_annotation.png) | ![Video](../img/screenshots/video_annotation_annotation.png) |

| Triage | Coreference | Conversation Tree |
|:---:|:---:|:---:|
| ![Triage](../img/screenshots/triage_inline.png) | Group mentions of the same entity across a document | Annotate branching conversation structures |

| Soft Label | Constant Sum | Semantic Differential |
|:---:|:---:|:---:|
| Probability distribution sliders | Points allocation across categories | Bipolar adjective rating scales |

| Ranking | Range Slider | Hierarchical Multiselect |
|:---:|:---:|:---:|
| Drag-and-drop reordering | Dual-thumb min-max range | Tree taxonomy with checkboxes |

## Core Schema Structure

All annotation schemas share these **required fields**:

- **`annotation_type`** (string): The type of annotation interface to use
- **`name`** (string): Unique identifier for this schema, used in results reporting
- **`description`** (string): Text displayed to annotators explaining what to do

Additional fields are specific to each annotation type and may be required or optional.

## Annotation Type Reference

`annotation_type` accepts the values below. The sections after this table cover the common ones in detail; for the rest, the Details column links to the guide that does. The Example column names a runnable project for every type that has one. Run one from the repository root with `python potato/flask_server.py start <example>/config.yaml -p 8000`.

| Type | What it does | Details | Example |
|---|---|---|---|
| `affect_grid` | Two-dimensional pad (valence by arousal, or any two axes) rated with one marker, optionally traced continuously while audio or video plays | [below](#40-affect-grid-affect_grid) | `examples/classification/affect-grid/` |
| `agent_interaction_graph` | Clickable agent-interaction graph: mark critical-path nodes + flag problematic edges | [multi agent annotation](../agent-evaluation/multi_agent_annotation.md) | `examples/agent-traces/interaction-graph/` |
| `agent_scorecard` | Per-agent + per-team scorecard with optional milestones (MultiAgentBench-style) | [multi agent annotation](../agent-evaluation/multi_agent_annotation.md) | `examples/agent-traces/agent-scorecard/` |
| `audio_annotation` | Audio segmentation and annotation with waveform visualization | [below](#10-audio-annotation-audio_annotation) | `examples/audio/audio-annotation/` |
| `bws` | Best-Worst Scaling: select the best and worst item from a set | [below](#31-best-worst-scaling-bws) | `examples/classification/iterative-bws/` |
| `click_reveal` | Click-to-reveal attention: the image starts blurred and each click shows a sharp circle, recorded with its position and time | [Click-to-reveal](multimedia/click_reveal.md) | `examples/image/click-reveal/` |
| `cursor_reveal` | Mouse-tracking reading (MoTR): text blurred except near the pointer, with the pointer path and per-word reading time recorded | [Mouse-tracking reading](text/cursor_reveal.md) | `examples/advanced/mouse-tracking-reading/` |
| `card_sort` | Drag-and-drop card sorting into predefined or user-created groups | [below](#21-card-sorting-card_sort) | `examples/classification/card-sort/` |
| `free_list` | Free listing: the participant lists items in a domain, in order, with per-item timing; the export computes salience (Smith's S, CSI) | [Free list](survey/free_list.md) | `examples/advanced/cultural-domain/` |
| `triad_test` | Triad test: pick the item most unlike the other two, with complete, balanced or sampled designs; the export builds the similarity matrix | [Triad test](survey/triad_test.md) | `examples/advanced/cultural-domain/` |
| `spectrogram_annotation` | Time-frequency boxes on an audio spectrogram, with Raven, Audacity and BirdNET import and export | [Spectrogram annotation](multimedia/spectrogram_annotation.md) | `examples/audio/bioacoustics-boxes/` |
| `geo_annotation` | Points, lines and polygons on a map (draw, pin, or classify regions), stored as GeoJSON | [Maps](spatial/geo_annotation.md) | `examples/advanced/dialect-map/` |
| `gene_model` | Curate gene models at a locus: take a predictor's model, edit its exons, coding region and isoforms with splice-site snapping and live checks, or answer no gene | [Gene models](science/gene_models.md) | `examples/advanced/gene-model-curation/` |
| `interlinear_gloss` | Interlinear glossed text: morpheme segmentation and Leipzig glosses per word, with alignment checks and FLExText/Toolbox import and export | [Interlinear gloss](text/interlinear_gloss.md) | `examples/span/interlinear-gloss/` |
| `list_experiment` | List experiment (item count technique): the sensitive statement is shown to the treatment group only, and the export estimates its prevalence | [Sensitive questions](measurement/sensitive_questions.md) | `examples/advanced/sensitive-questions/` |
| `randomized_response` | Randomized response (forced response or crosswise) for a sensitive yes/no question, with the prevalence estimated in the export | [Sensitive questions](measurement/sensitive_questions.md) | `examples/advanced/sensitive-questions/` |
| `viewer_selection` | What the annotator selected in a viewer display: residues in a `protein_structure`, calls and features plus the locus in a `genome_locus`, with optional labels and counts | [Protein structures](science/protein_structures.md) | `examples/advanced/protein-binding-site/` |
| `chemical_structure` | Draw or correct a chemical structure in the OpenChemLib editor, or paste a SMILES or molfile; stores molfile V3000, canonical SMILES and, with RDKit.js, the InChIKey | [Chemical structures](science/chemical_structures.md) | `examples/advanced/chemical-structure-correction/` |
| `peak_picking` | Pick peaks and integrate regions on a `spectrum` display (NMR, IR, MS), with per-peak fields and review of suggested peaks | [Spectra](science/spectra.md) | `examples/advanced/spectrum-peak-picking/` |
| `interval_label` | Label intervals, events or fixed-length epochs on a `time_series` display of a multi-channel recording | [Time series](science/time_series.md) | `examples/advanced/time-series-intervals/` |
| `microscopy` | Draw regions and classify cells on a multichannel OME-Zarr or OME-TIFF image, with channel, z and t controls | [Microscopy](science/microscopy.md) | `examples/image/multichannel-microscopy/` |
| `listening_test` | Listening tests: MUSHRA (ITU-R BS.1534), BS.1116, ACR, DCR, CCR, P.835 and ABX, with blinded samples and switching at the same position | [Listening tests](multimedia/listening_tests.md) | `examples/audio/listening-test-mushra/` |
| `ego_network` | Personal (ego) network: name generators, per-person questions, a dyad census and a sociogram, on survey pages or items | [Ego networks](structured/ego_network.md) | `examples/advanced/ego-network/` |
| `graph_annotation` | Label the nodes and edges of a graph from the item, confirm or reject proposed edges, add missing ones | [Graph annotation](structured/graph_annotation.md) | `examples/advanced/graph-annotation/` |
| `phylo_tree` | Label the branches of a Newick tree, e.g. foreground branches for a selection test; exports the tagged Newick | [Phylogenetic trees](science/phylogenetic_trees.md) | `examples/advanced/phylo-tree-selection/` |
| `web_replay` | Replay a recorded browsing session (rrweb) and label stretches and moments of it, e.g. usability problems | [Web session replays](multimedia/web_replay.md) | `examples/advanced/web-replay/` |
| `sequence_alignment` | Mark labelled regions (sequences by columns) on a multiple sequence alignment in FASTA or Stockholm | [Sequence alignments](science/sequence_alignments.md) | `examples/advanced/sequence-alignment/` |
| `music_score` | Select notes or measures in an engraved score (MEI, MusicXML, ABC) and label them, with an optional recording; Verovio is fetched with `potato vendor fetch verovio` | [Music scores](multimedia/music_scores.md) | `examples/advanced/music-score/` |
| `price_list` | Multiple price list: option A or B in each row, with the Holt & Laury (2002) and time-preference presets and an optional single switch point | [Price list](measurement/price_list.md) | `examples/advanced/incentivized-elicitation/` |
| `bdm` | Becker-DeGroot-Marschak bid: the most a participant would pay, paid from a price drawn after the study | [BDM bid](measurement/bdm.md) | `examples/advanced/incentivized-elicitation/` |
| `belief_elicitation` | A probability (0-100) or a distribution over bins that sums to 100, paid by the binarized scoring rule | [Belief elicitation](measurement/belief_elicitation.md) | `examples/advanced/incentivized-elicitation/` |
| `cloze` | Fill-in-the-blank passage, fixed or per item; the answer key stays on the server and scores the export | [cloze](text/cloze.md) | `examples/classification/cloze-test/` |
| `math_input` | A typed math answer in a math field (fractions, powers, roots as you type; LaTeX stored), optionally scored against a key the page never sees | [Math](text/math.md) | `examples/text/math-proof-grading/` |
| `code_review` | GitHub PR-style code review with inline comments and file ratings | [below](#24-code-review-code_review) | `examples/agent-traces/coding-agent-review/` |
| `confidence` | Confidence rating meta-annotation for any primary annotation | [below](#33-confidence-rating-confidence) | `examples/classification/confidence-calibrated/` |
| `conjoint` | Discrete choice conjoint analysis with side-by-side profile comparison | [below](#22-conjoint-analysis-conjoint) | `examples/classification/conjoint/` |
| `consensus_tracking` | Tag discussion acts per turn (proposal/agreement/disagreement/decision/concession) with cross-turn links to referenced proposals | [multi agent discussion](../agent-evaluation/multi_agent_discussion.md) | `examples/agent-traces/debate-judging/` |
| `constant_sum` | Allocate a fixed budget of points across categories | [below](#34-constant-sum-points-allocation-constant_sum) | `examples/classification/constant-sum/` |
| `context_attribution` | Tag how each turn uses earlier context (used correctly / hallucinated / ignored) with links to the source turn | [agent task recipes](../agent-evaluation/agent_task_recipes.md) | `examples/agent-traces/context-attribution/` |
| `coreference` | Coreference chain annotation for grouping mentions of the same entity | [below](#13-coreference-chains-coreference) | `examples/span/coreference/` |
| `emergent_behavior` | Cross-lane emergent-behavior tagging: mark turn-sets for collusion/groupthink/cascade/role-drift | [multi agent annotation](../agent-evaluation/multi_agent_annotation.md) | `examples/agent-traces/emergent-behavior/` |
| `episode_annotation` | Embodied robot episode: synchronized video streams and time-series lanes with phase, outcome and dense-reward annotation | [episodes](embodied/episodes.md) | `examples/embodied/lerobot-episode/` |
| `error_span` | MQM-style error span annotation with typed severity for quality evaluation | [below](#20-error-span-with-typed-severity-error_span) | `examples/classification/error-span/` |
| `event_annotation` | N-ary event annotation with triggers and typed arguments | [below](#30-event-annotation-event_annotation) | `examples/span/event-annotation/` |
| `extractive_qa` | SQuAD-style extractive question answering with answer span highlighting | [below](#17-extractive-qa-extractive_qa) | `examples/classification/extractive-qa/` |
| `failure_attribution` | Multi-agent failure attribution: responsible agent + decisive step + reason | [multi agent annotation](../agent-evaluation/multi_agent_annotation.md) | `examples/agent-traces/failure-attribution/` |
| `grounding_eval` | Grounding evaluation: bind referring expressions to image regions or points, with an explicit not-present answer | [vlm grounding](../agent-evaluation/vlm_grounding.md) | `examples/ai-assisted/grounding-eval/` |
| `gui_trajectory` | Computer-use/GUI agent step review: per-step screenshot + action correctness + click grounding | [multimodal agent annotation](../agent-evaluation/multimodal_agent_annotation.md) | `examples/agent-traces/gui-trajectory/` |
| `handoff_review` | Annotate agent-to-agent handoffs: inter-agent misalignment flags + quality | [multi agent annotation](../agent-evaluation/multi_agent_annotation.md) | `examples/agent-traces/handoff-review/` |
| `hierarchical_multiselect` | Hierarchical tree-structured multi-label selection | [below](#38-hierarchical-multi-label-selection-hierarchical_multiselect) | `examples/classification/hierarchical-multiselect/` |
| `image_annotation` | Image annotation with bounding boxes, polygons, freeform drawing, and landmarks | [below](#9-image-annotation-image_annotation) | `examples/image/image-annotation/` |
| `likert` | Likert scale rating | [below](#2-likert-scale-likert) | `examples/classification/likert/` |
| `multi_document_event` | Cross-document event annotation: template slots filled with evidence from many documents | [multi document events](../advanced/multi_document_events.md) | `examples/advanced/multi-document-events/` |
| `multimodal_reasoning` | Interleaved text/image/tool reasoning trace: per-step coherence + visual-hallucination rating | [multimodal agent annotation](../agent-evaluation/multimodal_agent_annotation.md) | `examples/agent-traces/multimodal-reasoning/` |
| `multirate` | Rate multiple items on a scale | [below](#7-multi-rate-multirate) | `examples/classification/multirate/` |
| `multiselect` | Multiple-choice checkbox selection | [below](#3-multiple-choice-multiselect) | `examples/classification/check-box/` |
| `number` | Numeric input field | [below](#8-number-input-number) | `examples/advanced/all-annotation-types/` |
| `pairwise` | Pairwise comparison of two items (binary selection or scale rating) | [below](#29-pairwise-comparison-pairwise) | `examples/classification/pairwise-scale/` |
| `process_reward` | Per-step process reward signals for PRM training | [below](#23-process-reward-process_reward) | `examples/agent-traces/cot-process-reward/` |
| `pure_display` | Display-only content (instructions, headers) | [below](#27-display-only-pure_display) | `examples/advanced/all-annotation-types/` |
| `radio` | Single-choice radio button selection | [below](#1-single-choice-radio) | `examples/classification/single-choice/` |
| `range_slider` | Dual-thumb slider for selecting an acceptable range | [below](#37-range-slider-dual-thumb-range_slider) | `examples/classification/range-slider/` |
| `ranking` | Drag-and-drop ranking of items by preference or relevance | [below](#36-ranking-drag-and-drop-ranking) | `examples/classification/ranking/` |
| `retrieval_relevance` | Grade each document a RAG agent retrieved; the grades are the labels the retrieval metrics score against | [Retrieval relevance](../agent-evaluation/retrieval_relevance.md) | `examples/agent-traces/rag-evaluation/` |
| `record_audio` | Record a spoken clip for each item, listen back and record again; the clips can be exported as items for a rating task | [Recording audio](multimedia/record_audio.md) | `examples/audio/record-audio/` |
| `tap_along` | Taps recorded with their audio time while a clip plays, with a key per tap type (beat and downbeat tapping) | [Tap-along](multimedia/tap_along.md) | `examples/audio/tap-along/` |
| `region_caption` | Region captioning: a free-text description per region drawn on the image, with caption agreement over matched regions | [vlm grounding](../agent-evaluation/vlm_grounding.md) | `examples/image/region-captioning/` |
| `rollout_evaluation` | World-model rollout evaluation: frame-locked video panels with temporal violation localization, preference and counterfactual plausibility | [world model eval](../agent-evaluation/world_model_eval.md) | `examples/agent-traces/world-model-rollouts/` |
| `rubric_eval` | Multi-criteria rubric evaluation grid for LLM and text quality assessment | [below](#18-rubric-evaluation-rubric_eval) | `examples/classification/rubric-eval/` |
| `select` | Dropdown selection | [below](#25-dropdown-selection-select) | `examples/advanced/all-annotation-types/` |
| `semantic_differential` | Bipolar adjective scales for measuring connotative meaning | [below](#35-semantic-differential-semantic_differential) | `examples/classification/semantic-differential/` |
| `slider` | Slider for selecting a value in a range | [below](#5-slider-slider) | `examples/classification/slider/` |
| `soft_label` | Probability distribution across labels via constrained sliders | [below](#32-soft-label-probability-distribution-soft_label) | `examples/classification/soft-label/` |
| `span` | Text span annotation/highlighting with optional entity linking to knowledge bases | [below](#4-text-span-selection-span) | `examples/span/span-labeling/` |
| `span_link` | Create relationships/links between spans (e.g., PERSON works_for ORGANIZATION) | [below](#26-span-linking-span_link) | `examples/span/span-linking/` |
| `spatial_annotation` | 3D point cloud annotation with oriented cuboids, points, polylines, and per-point segments | [point cloud](spatial/point_cloud.md) | `examples/spatial/kitti-cuboids/` |
| `volume_annotation` | 3D medical volumes (DICOM, NIfTI): three linked slice views, brush masks with interpolation, boxes and polygons | [volumes](multimedia/volume_annotation.md) | `examples/image/ct-volume/` |
| `speech_transcript` | Aligned-transcript speech-error annotation: per-segment ASR/TTS error tags + correction | [transcript formats](multimedia/transcript_formats.md) | `examples/agent-traces/speech-transcript/` |
| `table_grid` | Table-cell structure annotation: rows x cols grid + per-cell role (header/data/empty) | [multimodal agent annotation](../agent-evaluation/multimodal_agent_annotation.md) | `examples/agent-traces/table-grid/` |
| `temporal_grounding` | Video temporal grounding: mark gold event intervals with live IoU vs predicted | [multimodal agent annotation](../agent-evaluation/multimodal_agent_annotation.md) | `examples/agent-traces/temporal-grounding/` |
| `text` | Free-form text input | [below](#6-text-input-text) | `examples/classification/text-box/` |
| `text_edit` | Inline text editing with diff tracking for post-editing and correction tasks | [below](#19-text-edit-post-edit-text_edit) | `examples/classification/text-edit/` |
| `tiered_annotation` | Hierarchical multi-tier annotation for audio/video (ELAN-style) | [below](#15-tiered-annotation-tiered_annotation) | `examples/audio/tiered-annotation/` |
| `tool_call_review` | Per-tool-call correctness review (right tool / args / ordering) | [multi agent annotation](../agent-evaluation/multi_agent_annotation.md) | `examples/agent-traces/tool-call-review/` |
| `tool_contention` | Tool/resource-contention timeline: per-agent lanes + shared-resource collision classification | [multi agent annotation](../agent-evaluation/multi_agent_annotation.md) | `examples/agent-traces/tool-contention/` |
| `trajectory_edit` | Per-step trajectory correction/editing for SFT/DPO training data | [trajectory correction](../agent-evaluation/trajectory_correction.md) | `examples/agent-traces/trajectory-correction/` |
| `trajectory_eval` | Per-step trajectory evaluation with error taxonomy and severity scoring | [below](#39-trajectory-evaluation-trajectory_eval) | `examples/agent-traces/trajectory-evaluation/` |
| `tree_annotation` | Annotation of conversation tree nodes with path selection | [below](#14-conversation-tree-tree_annotation) | `examples/span/conversation-tree/` |
| `triage` | Binary accept/reject triage for rapid data curation | [below](#12-triage-triage) | `examples/advanced/triage/` |
| `vas` | Continuous visual analog scale for fine-grained magnitude estimation | [below](#16-visual-analog-scale-vas) | `examples/classification/vas/` |
| `video` | Video player display | [below](#28-video-player-video) | `examples/video/video-player/` |
| `video_annotation` | Video annotation with temporal segments, frame classification, keyframes, and object tracking | [below](#11-video-annotation-video_annotation) | `examples/video/video-frame-annotation/` |
| `voice_interaction` | Voice/full-duplex turn-taking: dual-track timeline + barge-in/overlap classification | [multimodal agent annotation](../agent-evaluation/multimodal_agent_annotation.md) | `examples/agent-traces/voice-interaction/` |

## Supported Annotation Types

### 1. Single Choice (`radio`)

Allows annotators to select exactly one option from a predefined list.

**Required Fields:**
- `labels` (list): Array of option labels to choose from

**Optional Fields:**
- `sequential_key_binding` (boolean): Enable keyboard shortcuts (1, 2, 3...)
- `horizontal` (boolean): Display options horizontally
- `display_config.num_columns` (integer, 1 to 12): Lay the options out in a grid with this many columns, filled row by row (default 1). On a screen narrower than 640 px the grid uses two columns. It can't be combined with `horizontal`.

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "radio"
    name: "topic_classification"
    description: "What is the main topic of this text?"
    labels: ["politics", "sports", "technology", "entertainment", "other"]
    sequential_key_binding: true
```

A long list reads better in columns:

```yaml
annotation_schemes:
  - annotation_type: "radio"
    name: "material"
    description: "What material is the object made of?"
    labels: [wood, metal, glass, plastic, fabric, leather, paper, rubber,
             ceramic, stone, foam, cork, sponge, felt, silicone, cardboard]
    display_config:
      num_columns: 4
```

Options can be pictures. When every label has an `image`, the options sit side
by side with the picture above the label text, wrapping on a narrow screen.
`image_alt` describes the picture for a screen reader; without it, the label
text is used. The URL may be a path such as `/static/...` or `/media/...`, an
`https://` URL, a `data:image/...` URI, or a path relative to the project's
`media_directory` (served under `/media/`); anything else is refused and the
option is shown as text. The stored value is still the label's `name`. Likert
and slider labels accept `image` and `image_alt` too, since a labelled likert
or slider is drawn as a radio.

```yaml
annotation_schemes:
  - annotation_type: "radio"
    name: "closeness"
    description: "Which picture best describes your relationship?"
    labels:
      - name: "1"
        image: /static/survey_assets/ios/ios-1.svg
        image_alt: "Self and Other circles, no overlap"
      - name: "7"
        image: /static/survey_assets/ios/ios-7.svg
        image_alt: "Self and Other circles, most overlap"
```

### 2. Likert Scale (`likert`)

Presents a rating scale with defined endpoints.

**Required Fields:**
- `min_label` (string): Text for the lowest rating
- `max_label` (string): Text for the highest rating
- `size` (integer): Number of scale points (minimum 2)

**Optional Fields:**
- `sequential_key_binding` (boolean): Enable keyboard shortcuts (1, 2, 3...)

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "likert"
    name: "quality_rating"
    description: "How would you rate the quality of this text?"
    min_label: "Very Poor"
    max_label: "Excellent"
    size: 5
    sequential_key_binding: true
```

To show a label on every point, give `labels` named `"1"` to `"<size>"` with
the text as `displayed_label`. The scale is then drawn as a list of options,
and the stored values are the same point numbers as an unlabelled scale's.

```yaml
    labels:
      - {name: "1", displayed_label: "Strongly disagree"}
      - {name: "2", displayed_label: "Disagree"}
      - {name: "3", displayed_label: "Neither agree nor disagree"}
      - {name: "4", displayed_label: "Agree"}
      - {name: "5", displayed_label: "Strongly agree"}
```

### 3. Multiple Choice (`multiselect`)

Allows annotators to select multiple options from a predefined list.

**Required Fields:**
- `labels` (list): Array of option labels to choose from

**Optional Fields:**
- `sequential_key_binding` (boolean): Enable keyboard shortcuts (1, 2, 3...)
- `has_free_response` (boolean): Add optional text input field
- `video_as_label` (boolean): Use video files as labels
- `label_requirement` (object): Set completion requirements
- `nothing_option` (boolean or string): Add a **None of these apply** checkbox, kept apart from the labels (default: off). A string sets its text. See below.
- `max_selections` (integer, at least 1): The most boxes an annotator may tick (default: no limit). A save with more, from the page or any other writer, gets a 400 and stores nothing. If you lower it after annotators have saved answers, an item with more ticks than the new cap cannot be saved, for any of its questions, until the annotator unticks down to the cap.

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "multiselect"
    name: "sentiment_analysis"
    description: "Select all emotions expressed in this text"
    labels: ["happy", "sad", "angry", "surprised", "neutral"]
    sequential_key_binding: true
```

**Capped selection (`max_selections`):**
```yaml
annotation_schemes:
  - annotation_type: "multiselect"
    name: "main_topics"
    description: "Pick at most two topics"
    labels: ["sports", "politics", "science", "arts", "health"]
    max_selections: 2
```

The scheme shows "Choose up to 2." above the options. A click or shortcut
that would tick a third box leaves it unticked, and the line changes to
"You can choose at most 2. Untick one to choose another." A "None" option is
never refused, because ticking it unticks the others. The "Other" text box
(`has_free_response`) does not count as a selection.

The server checks the same limit: an `/updateinstance` save (from the page,
an MCP agent or a script) that would store more than `max_selections` labels
for the scheme is refused with HTTP 400, and nothing in that save is
stored. `potato__get_task_spec` reports the limit as
`answer.max_selections`. `hierarchical_multiselect` has its own
`max_selections`, which the server also enforces.

**"None of these apply" (`nothing_option`):**
```yaml
annotation_schemes:
  - annotation_type: "multiselect"
    name: "topics"
    description: "Which topics does the post mention?"
    labels: ["sports", "politics", "science"]
    nothing_option: true          # or a string, such as "No topic"
```

An annotator who ticks no label stores no answer, the same as one who
skipped the question. With `nothing_option`, the scheme gets a checkbox under
the labels that records "none of these apply" as an answer. Ticking it unticks
the labels and clears the "Other" text, and ticking a label or typing in the
"Other" box unticks it. A ticked box answers a `required: true` question. The
answer is stored apart from the labels, as for the [marking
types](#nothing-to-mark), and exported in the same `<scheme>.nothing_here`
column. [Judge calibration](../ai-intelligence/judge_calibration.md), model
validation and the consensus export score it as an empty answer, and the
multiselect agreement measures (`mean_jaccard`, `alpha_masi`) count it as an
empty set, so two annotators who both tick it agree. Paper Mode does not read
it yet, so its multiselect agreement leaves those annotators out. A save that
sends a label and the box for one question keeps the label. Without the option a multiselect has no such checkbox, and a required
one needs a ticked label. A label named "None" also works: ticking it unticks
the other labels, but it is stored as a label.

**Video Labels Example:**
```yaml
annotation_schemes:
  - annotation_type: "multiselect"
    name: "gif_appropriateness"
    description: "Select all appropriate GIF replies"
    video_as_label: true
    labels:
      - name: "{{instance_obj.gifs[0]}}"
        videopath: "/files/{{instance_obj.gifs_path[0]}}"
      - name: "{{instance_obj.gifs[1]}}"
        videopath: "/files/{{instance_obj.gifs_path[1]}}"
    sequential_key_binding: true
```

### 4. Text Span Selection (`span`)

Allows annotators to highlight and label specific text spans.

**Required Fields:**
- `labels` (list): Array of label categories for spans

**Optional Fields:**
- `sequential_key_binding` (boolean): Enable keyboard shortcuts
- `bad_text_label` (string or object): Option for marking text as unannotatable.
  Write the text directly, or as `{label_content: <text>}`
- `attributes` (list): Typed values set on each span, such as a claim's
  stance. See [Span Attributes](#span-attributes)

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "span"
    name: "sentiment_spans"
    description: "Highlight positive and negative phrases"
    labels: ["positive", "negative", "neutral"]
    sequential_key_binding: true
    bad_text_label: "No answer"
```

**Label colors.** Give a label its own color by writing it as an object:

```yaml
    labels:
      - {name: "positive", color: "#22c55e"}
      - {name: "negative", color: "rgb(239, 68, 68)"}
      - "neutral"                     # takes the next palette color
```

Accepted forms are `#rrggbb`, `#rgb`, `rgb(r, g, b)` and `(r, g, b)`. Named
CSS colors such as `red` are not read. A color Potato cannot parse falls back
to an automatically assigned palette color; `potato validate` reports that,
and fails on it under `--strict`.

Alpha is not carried through. Potato takes the three channels from an `rgba()`
and applies its own opacity, so that highlights and label chips stay legible
over text at a consistent weight. Write the color you want at full strength.

### 5. Slider (`slider`)

Provides a continuous range for numerical ratings.

**Required Fields:**
- `min_value` (number): Minimum value
- `max_value` (number): Maximum value
- `starting_value` (number): Where the handle starts, between the two

**Optional Fields:**
- `step` (number): Increment size (default: 1)

An untouched slider stores nothing, so an item the annotator only opened has
no answer. To answer with the starting value, the annotator clicks the handle
in place, or presses Enter or Space with it focused.

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "slider"
    name: "confidence_score"
    description: "How confident are you in your assessment?"
    min_value: 0
    max_value: 100
    starting_value: 50
    step: 5
```

### 6. Text Input (`text`)

Allows free-form text responses.

**Required Fields:**
None beyond the core fields

**Optional Fields:**
- `labels` (list): Multiple text input fields with labels
- `textarea` (object): Configure multi-line input
  - `on` (boolean): Enable textarea mode
  - `rows` (integer): Number of rows
  - `cols` (integer): Number of columns
- `allow_paste` (boolean): Allow pasting (default: true)

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "text"
    name: "explanation"
    description: "Please explain your reasoning"
    textarea:
      on: true
      rows: 4
      cols: 50
    allow_paste: false
```

**Multiple Text Fields Example:**
```yaml
annotation_schemes:
  - annotation_type: "text"
    name: "feedback"
    description: "Provide feedback on different aspects"
    labels: ["What worked well?", "What could be improved?", "Additional comments"]
```

### 7. Multi-rate (`multirate`)

Presents a matrix where multiple options are rated on the same scale.

**Required Fields:**
- `options` (list): Items to be rated
- `labels` (list): Rating scale labels

**Optional Fields:**
- `display_config` (object): Layout configuration
  - `num_columns` (integer): Number of columns in the matrix
- `arrangement` (string): "vertical" or "horizontal"
- `label_requirement` (object): Set completion requirements
  - `required` (boolean): Force completion of all ratings
- `option_randomization` (boolean): Randomize option order
- `sequential_key_binding` (boolean): Enable keyboard shortcuts

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "multirate"
    name: "aspect_ratings"
    description: "Rate each aspect of the product"
    options: ["Quality", "Price", "Design", "Functionality"]
    labels: ["Poor", "Fair", "Good", "Very Good", "Excellent"]
    display_config:
      num_columns: 2
    arrangement: "vertical"
    label_requirement:
      required: true
    option_randomization: true
```

### 8. Number Input (`number`)

Allows numerical input with optional constraints.

**Required Fields:**
None beyond the core fields

**Optional Fields:**
- `min` (number): Minimum allowed value
- `max` (number): Maximum allowed value
- `step` (number): Increment size

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "number"
    name: "age"
    description: "What is your age?"
    min: 18
    max: 100
```

### 9. Image Annotation (`image_annotation`)

Allows annotators to draw bounding boxes (axis-aligned or rotated), polygons,
open polylines, ellipses and freeform shapes, place landmark points, and paint
segmentation masks on images.

**Required Fields:**
- `labels` (list): Label categories. Entries may be plain strings, or objects
  with `name`, `color`, `key_value`, and (for COCO round-tripping) `label_id`.
- `tools` (list): Which drawing tools to enable. One or more of
  `bbox`, `rotated_bbox`, `polygon`, `polyline`, `ellipse`, `freeform`,
  `landmark`, `keypoint_set`, `cuboid_2d`, `brush`, `eraser`, `fill`, `sam`.

**Optional Fields:**
- `source_field` (string): Instance field holding the image URL
- `zoom_enabled` / `pan_enabled` (boolean, default `true`)
- `min_annotations` / `max_annotations` (int)
- `brush_size` / `eraser_size` (int, default 20), `mask_opacity` (float, default 0.5)
- `fill_mode` (`"region"` default, or `"empty"`), `fill_tolerance` (0–255, default 32)
- `keybinding_profile` (`"v7"` default, or `"legacy"`)
- `carry_over` (`false` default, `"prompt"`, or `"auto"`)
- `ai_support` (object): AI-assisted detection settings

**Example:**
```yaml
annotation_schemes:
  - annotation_type: image_annotation
    name: object_detection
    description: "Draw boxes around all vehicles"
    source_field: image_url
    tools:
      - bbox
      - polygon
      - brush
    labels:
      - name: car
        color: "#FF6B6B"
        key_value: "1"
      - name: truck
        color: "#4ECDC4"
        key_value: "2"
```

There is **no** `annotation_mode` or `allow_multiple` option — enable multiple
entries in `tools` instead, and use `min_annotations` / `max_annotations` to
control how many annotations an image may carry.

See [Image Annotation](multimedia/image_annotation.md) for detailed documentation.

### 10. Audio Annotation (`audio_annotation`)

Allows annotators to segment and label audio files using waveform visualization.

**Required Fields:**
- `labels` (list): Array of label categories for audio segments

**Optional Fields:**
- `show_waveform` (boolean): Display waveform visualization (default: true)
- `allow_overlapping` (boolean): Allow overlapping segments

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "audio_annotation"
    name: "speaker_diarization"
    description: "Label who is speaking in each segment"
    labels: ["Speaker A", "Speaker B", "Overlap", "Silence"]
```

See [Audio Annotation](multimedia/audio_annotation.md) for detailed documentation.

### 11. Video Annotation (`video_annotation`)

Temporal segmentation, frame classification, keyframes, and object tracking on
video, with a waveform-style timeline.

**Required Fields:**
- `labels` (list): Label categories

**Optional Fields:**
- `mode` (string): One of `segment` (default), `frame`, `keyframe`, `tracking`,
  or `combined`
- `frame_stepping` (boolean): Enable frame-by-frame stepping controls
- `video_fps` (number): Frames per second, for frame/timecode display
- `segment_schemes` (list): Nested schemas applied to each segment; answers
  are stored on the segment under its `annotations` key
- `min_segments` / `max_segments` (int)
- `timeline_height` / `overview_height` (int)
- `zoom_enabled`, `playback_rate_control`, `show_timecode` (boolean)
- `tracking_options` (object): Settings for `tracking` mode

**Example:**
```yaml
annotation_schemes:
  - annotation_type: video_annotation
    name: action_recognition
    description: "Label the action being performed"
    mode: segment
    frame_stepping: true
    labels:
      - name: walking
        color: "#FF6B6B"
      - name: running
        color: "#4ECDC4"
```

There is **no** `annotation_mode` or `frame_step` option; the keys are `mode`
and `frame_stepping`, and `mode` accepts five values, not two.

See [Video Annotation](multimedia/video_annotation.md) for detailed documentation.

### 12. Triage (`triage`)

Prodigy-style binary accept/reject/skip interface for rapid data curation tasks.

**Required Fields:**
None beyond the core fields

**Optional Fields:**
- `accept_label` (string): Label for accept button (default: "Keep")
- `reject_label` (string): Label for reject button (default: "Discard")
- `skip_label` (string): Label for skip button (default: "Unsure")
- `auto_advance` (boolean): Auto-advance to next item (default: true)
- `show_progress` (boolean): Show progress bar (default: true)
- `accept_key` (string): Keyboard shortcut for accept (default: "1")
- `reject_key` (string): Keyboard shortcut for reject (default: "2")
- `skip_key` (string): Keyboard shortcut for skip (default: "3")

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "triage"
    name: "data_quality"
    description: "Is this data sample suitable for training?"
    auto_advance: true
    show_progress: true
```

See [Triage](triage.md) for detailed documentation.

### 13. Coreference Chains (`coreference`)

Groups text spans that refer to the same entity into coreference chains.

**Required Fields:**
- `span_schema` (string): Name of the span schema providing mentions

**Optional Fields:**
- `entity_types` (list): Entity type categories for classification
- `allow_singletons` (boolean): Allow single-mention chains (default: true)
- `visual_display.highlight_mode` (string): Display style - "background", "bracket", or "underline"

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "span"
    name: "mentions"
    description: "Highlight entity mentions"
    labels: ["MENTION"]

  - annotation_type: "coreference"
    name: "entity_chains"
    description: "Group mentions of the same entity"
    span_schema: "mentions"
    entity_types: ["PERSON", "ORGANIZATION", "LOCATION"]
```

See [Coreference Annotation](text/coreference_annotation.md) for detailed documentation.

### 14. Conversation Tree (`tree_annotation`)

Enables annotation of hierarchical conversation structures with per-node rating and path selection.

**Required Fields:**
None beyond the core fields

**Optional Fields:**
- `node_scheme` (object): Annotation scheme for individual nodes
- `path_selection.enabled` (boolean): Enable path selection
- `path_selection.description` (string): Path selection instructions
- `branch_comparison.enabled` (boolean): Enable branch comparison mode

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "tree_annotation"
    name: "response_eval"
    description: "Evaluate conversation responses"
    node_scheme:
      annotation_type: "likert"
      min_label: "Poor"
      max_label: "Excellent"
      size: 5
    path_selection:
      enabled: true
      description: "Select the best conversation path"
```

See [Conversation Tree Annotation](structured/conversation_tree_annotation.md) for detailed documentation.

### 15. Tiered Annotation (`tiered_annotation`)

ELAN-style hierarchical multi-tier annotation for audio and video content. Supports parent-child relationships between tiers with various constraint types.

**Required Fields:**
- `source_field` (string): Field name containing media URL
- `tiers` (list): List of tier definitions

**Optional Fields:**
- `media_type` (string): "audio" or "video" (default: "audio")
- `tier_height` (integer): Height per tier row in pixels (default: 50)
- `show_tier_labels` (boolean): Show tier name labels (default: true)
- `collapsed_tiers` (list): Tier names to start collapsed
- `zoom_enabled` (boolean): Enable zoom controls (default: true)
- `playback_rate_control` (boolean): Show playback speed controls (default: true)

**Tier Definition:**
- `name` (string): Tier identifier
- `tier_type` (string): "independent" or "dependent"
- `parent_tier` (string): Parent tier name (for dependent tiers)
- `constraint_type` (string): "time_subdivision", "included_in", "symbolic_association", or "symbolic_subdivision"
- `labels` (list): Available annotation labels with name and color

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "tiered_annotation"
    name: "linguistic_tiers"
    description: "Annotate speech with hierarchical tiers"
    source_field: audio_url
    media_type: audio
    tiers:
      - name: utterance
        tier_type: independent
        labels:
          - name: Speaker_A
            color: "#4ECDC4"
          - name: Speaker_B
            color: "#FF6B6B"
      - name: word
        tier_type: dependent
        parent_tier: utterance
        constraint_type: time_subdivision
        labels:
          - name: Word
            color: "#95E1D3"
```

See [Tiered Annotation](multimedia/tiered_annotation.md) for detailed documentation.

### 16. Visual Analog Scale (`vas`)

A continuous line scale with no tick marks or discrete bins. Returns a precise float value. Psychophysically superior to Likert scales for fine-grained judgments.

```yaml
annotation_schemes:
  - annotation_type: vas
    name: pain_level
    description: "Rate the intensity of pain described"
    left_label: "No pain"
    right_label: "Worst imaginable"
    min_value: 0
    max_value: 100
    show_value: false
```

See [Visual Analog Scale](measurement/vas.md) for detailed documentation.

### 17. Extractive QA (`extractive_qa`)

SQuAD-style question answering — display a question, annotator highlights the answer span in the passage.

```yaml
annotation_schemes:
  - annotation_type: extractive_qa
    name: answer_span
    description: "Highlight the answer in the passage"
    question_field: "question"
    allow_unanswerable: true
```

See [Extractive QA](text/extractive_qa.md) for detailed documentation.

### 18. Rubric Evaluation (`rubric_eval`)

Multi-criteria rating grid for LLM evaluation. Rate items on multiple criteria simultaneously.

```yaml
annotation_schemes:
  - annotation_type: rubric_eval
    name: quality
    description: "Evaluate response quality"
    scale_points: 5
    criteria:
      - name: helpfulness
        description: "Does it answer the question?"
      - name: accuracy
        description: "Is the information correct?"
    show_overall: true
```

See [Rubric Evaluation](measurement/rubric_eval.md) for detailed documentation.

### 19. Text Edit / Post-Edit (`text_edit`)

Inline text editing with real-time diff visualization and edit distance tracking.

```yaml
annotation_schemes:
  - annotation_type: text_edit
    name: post_edit
    description: "Correct the machine translation"
    source_field: "mt_output"
    show_diff: true
    show_edit_distance: true
```

See [Text Edit](text/text_edit.md) for detailed documentation.

### 20. Error Span with Typed Severity (`error_span`)

MQM-style error annotation — mark error spans with configurable error types, severity levels, and quality scoring.

```yaml
annotation_schemes:
  - annotation_type: error_span
    name: translation_quality
    description: "Mark errors in the translation"
    error_types:
      - name: Accuracy
        subtypes: ["Omission", "Mistranslation"]
      - name: Fluency
        subtypes: ["Grammar", "Spelling"]
    show_score: true
```

See [Error Span](text/error_span.md) for detailed documentation.

### 21. Card Sorting (`card_sort`)

Drag-and-drop grouping of items into predefined or user-created categories.

```yaml
annotation_schemes:
  - annotation_type: card_sort
    name: topic_groups
    description: "Sort items into topic groups"
    mode: closed
    groups: ["Science", "Politics", "Sports"]
    items_field: "items"
```

See [Card Sorting](structured/card_sort.md) for detailed documentation.

### 22. Conjoint Analysis (`conjoint`)

Discrete choice between multi-attribute profile cards for preference elicitation and attribute importance estimation.

```yaml
annotation_schemes:
  - annotation_type: conjoint
    name: preference
    description: "Which option do you prefer?"
    profiles_per_set: 3
    attributes:
      - name: Speed
        levels: ["Fast", "Medium", "Slow"]
      - name: Price
        levels: ["$10", "$20", "$50"]
    show_none_option: true
```

See [Conjoint Analysis](comparison/conjoint.md) for detailed documentation.

### 23. Process Reward (`process_reward`)

Binary per-step correctness signals for Process Reward Model (PRM) training. Two modes: `first_error` (click first wrong step, rest auto-marked) and `per_step` (annotate each independently).

```yaml
  - annotation_type: process_reward
    name: step_rewards
    description: "Mark the first incorrect step"
    steps_key: structured_turns
    mode: first_error
```

See [Coding Agent Annotation](../agent-evaluation/coding_agent_annotation.md) for detailed documentation.

### 24. Code Review (`code_review`)

GitHub PR review-style annotation with inline diff comments, file-level ratings, and overall verdict. Click on diff lines in the `coding_trace` display to add comments.

```yaml
  - annotation_type: code_review
    name: review
    description: "Review the code changes"
    comment_categories: [bug, style, suggestion, security]
    verdict_options: [approve, request_changes, comment_only]
    file_rating_dimensions: [correctness, quality]
```

See [Coding Agent Annotation](../agent-evaluation/coding_agent_annotation.md) for detailed documentation.

### 25. Dropdown Selection (`select`)

A dropdown menu for selecting a single option from a predefined list. Supports predefined datasets (country, ethnicity, religion).

**Required Fields:**
- `labels` (list or string): the options, as a list or as the path of a text file with one option per line. `use_predefined_labels` can stand in for it.

**Optional Fields:**
- `use_predefined_labels` (string): Use built-in label sets - "country", "ethnicity", or "religion". With `labels` also set, the page shows the built-in list and a warning says `labels` is ignored.

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "select"
    name: "genre"
    description: "Select the genre of this text"
    labels: ["news", "opinion", "review", "social_media"]
```

A long list can live in a file:

```yaml
annotation_schemes:
  - annotation_type: "select"
    name: "language"
    description: "Which language is this text in?"
    labels: "options/languages.txt"
```

The path is relative to `task_dir`, then to the config file's directory, and
must stay inside `task_dir`. Blank lines are skipped, and an empty file or an
option listed twice is refused. The file is read when the server starts, so an
edit to it takes a restart. This works in survey phase files too.

### 26. Span Linking (`span_link`)

Creates typed relationships between previously annotated spans. Works with a span annotation schema to add directed or undirected links with visual arc rendering.

**Required Fields:**
- `span_schema` (string): Name of the span schema to link from
- `link_types` (list): Link type definitions with `name` and optional constraints

**Optional Fields:**
- `link_types[].directed` (boolean): Whether link is directed (default: false)
- `link_types[].allowed_source_labels` / `allowed_target_labels` (list): Constrain which span labels can be source/target
- `visual_display` (object): Arc rendering options

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "span_link"
    name: "relations"
    description: "Annotate relationships between entities"
    span_schema: "entities"
    link_types:
      - name: "WORKS_FOR"
        directed: true
        allowed_source_labels: ["PERSON"]
        allowed_target_labels: ["ORGANIZATION"]
```

See [Span Linking](text/span_linking.md) for detailed documentation.

### 27. Display Only (`pure_display`)

Renders read-only text content without interactive elements. Useful for instructions, headers, or formatted content within annotation forms.

**Required Fields:**
- `description` (string): Text to display (supports markdown-style headers)

**Optional Fields:**
- `labels` (list): Additional text content to render
- `allow_html` (boolean): Enable sanitized HTML rendering

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "pure_display"
    name: "instructions"
    description: "## Please read the text carefully before annotating"
```

### 28. Video Player (`video`)

Embeds a video player for display alongside other annotation schemas. This is for video playback only — use `video_annotation` for annotating video content.

**Required Fields:**
- `video_path` (string): Path to video file or URL

**Optional Fields:**
- `autoplay` (boolean): Auto-start playback (default: false)
- `loop` (boolean): Loop playback (default: false)
- `controls` (boolean): Show player controls (default: true)
- `custom_css` (object): Width/height settings

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "video"
    name: "video_display"
    description: "Watch the video below"
    video_path: "videos/sample.mp4"
    controls: true
```

### 29. Pairwise Comparison (`pairwise`)

Compares two items side-by-side with three modes: binary (clickable tiles), scale (slider), or multi_dimension (multiple dimensions).

**Required Fields:**
- `mode` (string): "binary", "scale", or "multi_dimension"

**Optional Fields:**
- `labels` (list): Custom labels for items (default: ["A", "B"])
- `allow_tie` (boolean): Show tie/no-preference option (default: false)
- `scale` (object): For scale mode — `min`, `max`, `step`, `labels.min/max/center`
- `dimensions` (list): For multi_dimension mode — list of comparison dimensions
- `justification` (object): Optional reason selection and rationale textarea
- `sequential_key_binding` (boolean): Enable keyboard shortcuts

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "pairwise"
    name: "preference"
    description: "Which response is better?"
    mode: "binary"
    labels: ["Response A", "Response B"]
    allow_tie: true
```

See [Pairwise Comparison](comparison/pairwise_annotation.md) for detailed documentation.

### 30. Event Annotation (`event_annotation`)

Marks events with triggers and typed arguments. Works with span annotations to identify trigger words and fill argument roles.

**Required Fields:**
- `span_schema` (string): Name of the span schema for entities/triggers
- `event_types` (list): Event type definitions with arguments

**Optional Fields:**
- `event_types[].trigger_labels` (list): Span labels that can trigger this event
- `event_types[].arguments[].required` (boolean): Whether argument is mandatory
- `visual_display` (object): Arc rendering options

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "event_annotation"
    name: "events"
    description: "Annotate events with triggers and arguments"
    span_schema: "entities"
    event_types:
      - type: "ATTACK"
        trigger_labels: ["EVENT_TRIGGER"]
        arguments:
          - role: "attacker"
            entity_types: ["PERSON", "ORGANIZATION"]
```

See [Event Annotation](text/event_annotation.md) for detailed documentation.

### 31. Best-Worst Scaling (`bws`)

Select best and worst items from a tuple for efficient ordinal ranking. Keyboard shortcuts enable rapid annotation.

**Required Fields:**
- `best_description` (string): Question text for best selection
- `worst_description` (string): Question text for worst selection

**Optional Fields:**
- `tuple_size` (integer): Items per tuple (default: 4)
- `sequential_key_binding` (boolean): Enable keyboard shortcuts

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "bws"
    name: "sentiment_bws"
    description: "Sentiment Intensity"
    best_description: "Which expresses the MOST positive sentiment?"
    worst_description: "Which expresses the LEAST positive sentiment?"
```

See [Best-Worst Scaling](comparison/bws.md) for detailed documentation.

### 32. Soft Label / Probability Distribution (`soft_label`)

Constrained sliders where values must sum to a fixed total (default 100). Annotators distribute probability across labels.

**Required Fields:**
- `labels` (list): Label names for distribution

**Optional Fields:**
- `total` (number): Sum constraint (default: 100)
- `min_per_label` (number): Minimum per label (default: 0)
- `show_distribution_chart` (boolean): Show bar chart visualization (default: true)

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "soft_label"
    name: "sentiment_dist"
    description: "Distribute probability across sentiment labels"
    labels: ["Positive", "Neutral", "Negative"]
    total: 100
```

See [Soft Label](measurement/soft_label.md) for detailed documentation.

### 33. Confidence Rating (`confidence`)

Rates annotator confidence paired with a primary annotation. Supports Likert-style discrete scale or continuous slider.

**Required Fields:**
- (none beyond core fields)

**Optional Fields:**
- `target_schema` (string): Name of the primary schema this confidence is for
- `scale_type` (string): "likert" (default) or "slider"
- `scale_points` (integer): Number of points for Likert (default: 5)
- `labels` (list): Custom scale labels

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "confidence"
    name: "confidence"
    description: "How confident are you in your label?"
    target_schema: "sentiment"
    scale_points: 5
```

See [Confidence Annotation](measurement/confidence_annotation.md) for detailed documentation.

### 34. Constant Sum / Points Allocation (`constant_sum`)

Distributes a fixed point budget across categories using number inputs or sliders.

**Required Fields:**
- `labels` (list): Category names

**Optional Fields:**
- `total_points` (number): Point budget (default: 100)
- `min_per_item` (number): Minimum per item (default: 0)
- `input_type` (string): "number" (default) or "slider"

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "constant_sum"
    name: "topic_relevance"
    description: "Allocate 100 points across topics by relevance"
    labels: ["Politics", "Technology", "Sports"]
    total_points: 100
```

See [Constant Sum](measurement/constant_sum.md) for detailed documentation.

### 35. Semantic Differential (`semantic_differential`)

Matrix of bipolar adjective scales. Each row pairs left and right poles with radio buttons between them.

**Required Fields:**
- `pairs` (list): List of [left_adjective, right_adjective] pairs

**Optional Fields:**
- `scale_points` (integer): Number of points per scale (default: 7)

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "semantic_differential"
    name: "word_connotation"
    description: "Rate the word on each dimension"
    scale_points: 7
    pairs:
      - ["Good", "Bad"]
      - ["Strong", "Weak"]
      - ["Active", "Passive"]
```

See [Semantic Differential](measurement/semantic_differential.md) for detailed documentation.

### 36. Ranking / Drag-and-Drop (`ranking`)

Draggable list for reordering items by preference or quality. Supports mouse drag, arrow buttons, and keyboard controls.

**Required Fields:**
- `labels` (list): Items to rank

**Optional Fields:**
- `allow_ties` (boolean): Let the annotator tie an item with the one above it; stored as `A=B` (default: false)
- `top_k` (integer, 1 to the number of labels): Rank only the top N; the rest stay unranked (default: rank every label)

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "ranking"
    name: "response_quality"
    description: "Rank responses from best to worst"
    labels: ["Response A", "Response B", "Response C"]
```

**Top 3 of 7, with ties:**
```yaml
annotation_schemes:
  - annotation_type: "ranking"
    name: "favourite_features"
    description: "Pick and order your three most important features"
    labels: ["Price", "Battery", "Camera", "Screen", "Size", "Weight", "Brand"]
    top_k: 3
    allow_ties: true
```

See [Ranking](comparison/ranking.md) for detailed documentation.

### 37. Range Slider / Dual-Thumb (`range_slider`)

Goldilocks slider with two draggable handles for selecting a min-max range.

**Required Fields:**
- (none beyond core fields)

**Optional Fields:**
- `min_value` (number): Minimum value (default: 0)
- `max_value` (number): Maximum value (default: 100)
- `step` (number): Step size (default: 1)
- `left_label` / `right_label` (string): Endpoint labels
- `show_values` (boolean): Display numeric values (default: true)

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "range_slider"
    name: "formality_range"
    description: "What range of formality is appropriate?"
    min_value: 0
    max_value: 100
    left_label: "Very informal"
    right_label: "Very formal"
```

See [Range Slider](measurement/range_slider.md) for detailed documentation.

### 38. Hierarchical Multi-Label Selection (`hierarchical_multiselect`)

Expandable/collapsible tree of checkboxes for hierarchical taxonomy selection. Supports automatic parent/child selection and search filtering.

**Required Fields:**
- `taxonomy` (object): Nested dict/list defining the label hierarchy

**Optional Fields:**
- `auto_select_children` (boolean): Auto-select children when parent selected (default: false)
- `auto_select_parent` (boolean): Auto-select parent when all children selected (default: false)
- `show_search` (boolean): Show search/filter box (default: false)
- `max_selections` (integer): Maximum selections allowed

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "hierarchical_multiselect"
    name: "topic_hierarchy"
    description: "Select topics that apply"
    taxonomy:
      Science:
        Physics: ["Quantum Mechanics", "Thermodynamics"]
        Biology: ["Genetics"]
      Technology: ["AI", "Blockchain"]
    show_search: true
```

See [Hierarchical Multi-Label Selection](structured/hierarchical_multiselect.md) for detailed documentation.

### 39. Trajectory Evaluation (`trajectory_eval`)

Per-step error marking for agent/LLM traces. Marks each step with correctness status, structured error types, severity levels, and optional scoring.

**Required Fields:**
- (none beyond core fields)

**Optional Fields:**
- `steps_key` (string): Key in instance data containing steps (default: "steps")
- `step_text_key` (string): Key for step text (default: "action")
- `correctness_options` (list): Status options (default: ["correct", "incorrect", "partially_correct"])
- `error_types` (list): Error type definitions with optional subtypes
- `severities` (list): Severity levels with penalty weights
- `show_score` (boolean): Display cumulative score (default: true)
- `max_score` (integer): Score before any deductions (default: 100)

The score deducts a step's `severity` weight, and only for steps marked
something other than `correct`. While any step is unjudged, or any step marked
wrong has no severity chosen, Next is blocked and the readout says the number is
not final. The stored `score` is then `null`, with `score_complete: false`
beside it. Marking a step `correct` clears the severity it carried while it was
wrong.

**Example:**
```yaml
annotation_schemes:
  - annotation_type: "trajectory_eval"
    name: "step_evaluation"
    description: "Evaluate each agent step"
    steps_key: "steps"
    error_types:
      - name: "reasoning"
        subtypes: ["logical_error", "factual_error"]
      - name: "execution"
        subtypes: ["wrong_tool", "wrong_args"]
    severities:
      - name: "minor"
        weight: -1
      - name: "major"
        weight: -5
```

See [Trajectory Evaluation](../agent-evaluation/trajectory_eval.md) for detailed documentation.

### 40. Affect Grid (`affect_grid`)

Rates two dimensions with one marker on a square or circular pad, such as valence (left to right) and arousal (bottom to top). The annotator clicks, drags or uses the arrow keys. The answer is `{"x": .., "y": ..}`, and the scheme stays unanswered until the marker is placed. With `continuous`, the marker position is also recorded `sample_hz` times a second (10 by default) while an audio or video field plays.

```yaml
annotation_schemes:
  - annotation_type: affect_grid
    name: affect
    description: "How does this sentence feel?"
    x_axis: {name: valence, min: -1, max: 1, min_label: Unpleasant, max_label: Pleasant}
    y_axis: {name: arousal, min: -1, max: 1, min_label: Calm, max_label: Excited}
    shape: circle
    quadrant_labels: {top_left: Tense, top_right: Excited, bottom_left: Sad, bottom_right: Relaxed}
```

See [Affect Grid](measurement/affect_grid.md) for detailed documentation.

## Advanced Features

### Discontinuous Span Selection

For span annotation, you can enable discontinuous span selection, allowing annotators to select multiple non-contiguous text ranges as part of a single span annotation:

```yaml
annotation_schemes:
  - annotation_type: "span"
    name: "phrases"
    description: "Highlight relevant phrases (Ctrl/Cmd+click to add more)"
    labels: ["RELEVANT", "IRRELEVANT"]
    allow_discontinuous: true
```

When enabled:
- Hold **Ctrl** (Windows/Linux) or **Cmd** (Mac) while selecting text to add additional ranges
- All selected ranges are stored as part of the same annotation
- Useful for split antecedents, discontinuous constituents, or multi-part expressions

### Snapping Spans to Units

Some protocols mark whole tokens or clauses rather than character ranges.
Give the span scheme `span_units`, and a selection grows to cover every unit
it touches. A plain click inside a unit marks that whole unit.

```yaml
annotation_schemes:
  - annotation_type: span
    name: propositions
    description: "Click each salient proposition"
    labels: [salient]
    span_units:
      field: clauses          # the item's own units
```

`span_units: words` uses words (runs of letters and digits, with an
apostrophe inside a word kept) and single punctuation marks, computed on the
page. `span_units: {field: <name>}` reads the units from that item field,
either as a list of strings found in the text in order or as a list of
`[start, end]` character offsets (end exclusive, in the same basis as span
offsets):

```json
{"id": "p1",
 "text": "The committee approved the budget after a long debate, but the mayor vetoed it.",
 "clauses": ["The committee approved the budget", "after a long debate,", "but the mayor vetoed it."]}
```

When an item's field is missing, or its units do not fit the text, the server
log names the item and that item's spans are not snapped. Units given as
offsets are also checked when a span is saved: a span that does not start and
end at unit boundaries is refused, from the page or from any other writer.
Words and units given as strings are snapped on the page only. Ctrl/Cmd selections on a
discontinuous scheme snap the same way. Units mark where a span may start and
end; they do not stop two spans from overlapping.

### Entity Linking

Span annotations can be linked to external knowledge bases like Wikidata:

```yaml
annotation_schemes:
  - annotation_type: "span"
    name: "ner"
    description: "Highlight and link named entities"
    labels: ["PERSON", "ORG", "LOC"]
    entity_linking:
      enabled: true
      knowledge_bases:
        - name: wikidata
          type: wikidata
          language: en
      auto_search: true
      required: false
```

See [Entity Linking](text/entity_linking.md) for detailed documentation.

### Span Attributes

A span can carry typed values besides its label, such as the stance of a
claim or whether a statement is hedged. Declare them in an `attributes`
block. It is the same block that image shapes, video tracks and point-cloud
objects use; [Per-Object Attributes](multimedia/object_attributes.md) lists
every key.

```yaml
annotation_schemes:
  - annotation_type: span
    name: evidence
    description: Highlight claims and the evidence offered for them
    labels: [claim, evidence, concession]
    attributes:
      - name: stance
        type: select
        options: [for, against, neutral]
        labels: [claim]          # only claims have a stance
        required: true
      - name: hedged
        type: bool
        default: false
```

Each span whose label has attributes gets a chip beside the label. The chip
shows the values set (`against · hedged`). While a required value is unset it
reads `stance?` in the warning colours. Spans whose label has no attributes
get no chip.

Click the chip to open the attribute panel for that span. The panel sits
under the scheme's labels. When you make a span whose label has a required
attribute, the panel opens at once with focus on its first field. Tab moves
between the fields. Esc closes the panel and puts focus back on the chip.
Keys you press in the panel do not trigger label shortcuts.

Next is refused while any span lacks a required value, and the banner says how
many spans still need one. A required field hidden by `show_if` does not
count. As with every required question, the page does this check and a save
to `/updateinstance` is stored without it. `potato__submit_annotation` refuses
a span that leaves a required attribute unset.

When a save sends a value that does not fit the scheme, such as an option not
in the list, the span keeps the value it already had for that attribute. A
value for a field that `show_if` hides is not stored, and a text value holds
at most 10,000 characters. An `attributes` object replaces the span's values,
so `{}` clears them. A save that sends no object, or `null`, keeps them.

Changing an attribute updates the span in place. It keeps its id, its links
and its entity link, and the item still holds one span.

Each stored span keeps its values in an `attributes` object, in the user's
state file and in `potato export` records. `spans.parquet` and the Hugging Face
spans dataset write it as a JSON column, and the adjudication view shows it.
Span pre-annotations can carry `attributes` as well. Over MCP,
`potato__get_task_spec` lists the attributes, a span sent to
`potato__submit_annotation` can include `attributes`, and a value that does
not fit the scheme is refused with the reason.

With two or more annotators, `/admin/iaa` reports agreement on each attribute.
The units are the spans that both annotators marked in the same place: in the
same display field, with characters overlapping by at least half of the two
spans' combined extent. The agreement levels are those in
[Agreement over attributes](multimedia/object_attributes.md#agreement-over-attributes).

`examples/conversation/threaded-forum/` puts a required `stance` on each claim.

### Keyboard Shortcuts

Most annotation types support `sequential_key_binding: true` to enable keyboard shortcuts:
- Numbers 1-9 map to the first 9 options in the order they are listed
- For more than 9 options, use custom key bindings

### Tooltips

Add tooltips to labels for additional guidance:

```yaml
labels:
  - name: "Economic"
    tooltip_file: "config/tooltips/economic.html"
    key_value: "1"
```

### Label Requirements

The `label_requirement` field controls validation behavior for annotation schemas:

**General Required Validation:**
```yaml
label_requirement:
  required: true  # Makes all fields in this schema required
```

**Specific Label Required Validation:**
```yaml
label_requirement:
  required_label: "specific_option"  # Only this specific option is required
```

**Multiple Labels Required:**
```yaml
label_requirement:
  required_label: ["option1", "option2"]  # Only these specific options are required
```

When `required: true` is set, annotators must complete all fields in the schema before they can proceed to the next instance. This is particularly useful for ensuring data quality in multi-rate and other complex annotation tasks.

With `required_label`, the annotator must choose one of the listed options to
continue. The server checks this on every page: a participant who chose
"I disagree" on a consent question that requires "I agree" is kept on the
page (HTTP 400), however the request was sent. Free text in the
`has_free_response` field of a radio or multiselect answers `required: true`,
but not `required_label`.

For a question answered by drawing or marking (image boxes, tiers, a timeline,
a volume), `required: true` needs at least one shape, segment or mark. A widget
the annotator cleared again holds an empty structure, and that is not an
answer.

#### Nothing to mark

Some items have nothing to mark: no calls in the clip, no person in the
sentence, no car in the photo. A required marking question offers a
**Nothing to mark here** checkbox under the widget, and ticking it answers the
question. It appears on required schemes of these types: `image_annotation`,
`audio_annotation`, `video_annotation`, `spectrogram_annotation`,
`spatial_annotation`, `volume_annotation`, `tiered_annotation`, `span`,
`span_link`, `coreference`, `event_annotation`, `error_span`,
`interval_label`, `peak_picking`, `microscopy`, `viewer_selection`,
`geo_annotation` and `speech_transcript`. `grounding_eval`,
`rollout_evaluation` and `extractive_qa` have their own control ("Not
present", "clean", "Unanswerable") and do not get one. A `multiselect` gets
a **None of these apply** box only when its scheme sets `nothing_option`,
whether or not it is required (see [Multiple
Choice](#3-multiple-choice-multiselect)).

```yaml
annotation_schemes:
  - annotation_type: spectrogram_annotation
    name: calls
    description: Box every bird call
    required: true
    nothing_option: "No calls in this clip"   # the checkbox text
  - annotation_type: image_annotation
    name: cars
    description: Box every car
    required: true
    nothing_option: false                     # no checkbox: every item needs a box
```

The answer is stored apart from the scheme's labels, in the annotator's
`user_state.json` (`instance_id_to_nothing`). The CSV and TSV exports give it a
`<scheme>.nothing_here` column, and the JSONL export a `nothing_here` list per
record. If an item has marks for the scheme as well, the marks are the answer.
The [adjudication page](../administration/adjudication.md) lists the
annotators who answered it, [project snapshots](../tools/snapshots.md) record
it, and a machine annotator sends it over [MCP](../tools/mcp_server.md) in
`submit_annotation`'s `nothing_here`.
The checkbox text is the `nothing_here` UI string, translated with the rest of
the page (`ui_language`).

Questions asked per segment (`segment_schemes` on audio, video or tiers) get
no checkbox, because their answers are stored inside the parent's segments. A
training question can have it as its correct answer: `{"nothing_here": true}`
(see [Training Phase](../workflow/training_phase.md#correct-answers-format)).

A `pure_display` or `video` scheme is never required, because it stores
nothing to answer. `require_fully_annotated` skips them, and `required: true`
on one has no effect.

When the server refuses Next, the page marks each question it named, including
image, span, link and other widgets the browser cannot check itself. The mark
goes away when the annotator works in that question.

### Multiple Schemas

Combine different annotation types in a single task:

```yaml
annotation_schemes:
  - annotation_type: "radio"
    name: "overall_sentiment"
    description: "What is the overall sentiment?"
    labels: ["positive", "negative", "neutral"]

  - annotation_type: "span"
    name: "sentiment_spans"
    description: "Highlight specific sentiment phrases"
    labels: ["positive", "negative"]

  - annotation_type: "text"
    name: "explanation"
    description: "Explain your reasoning"
```

## Configuration Options

### Task-Level Settings

```yaml
# Page title
annotation_task_name: "Sentiment Analysis Task"

# Codebook URL (displayed to annotators)
annotation_codebook_url: "https://docs.google.com/document/d/example"

# Hide navigation bar (for crowdworking)
hide_navbar: false

# Custom HTML for the annotation form area (optional)
task_layout: "templates/my_layout.html"
```

### Layouts

Without `task_layout`, Potato generates the annotation form from
`annotation_schemes`. Set `task_layout` to an HTML file in your project to
replace that form with your own markup. It applies to the annotation page
only. A phase page takes its own `task_layout` inside its `phases:` entry.
See [Layout Customization](../configuration/layout_customization.md).

`html_layout` and `surveyflow_html_layout` are legacy keys and have no effect.

## Best Practices

1. **Use descriptive names**: Schema names appear in results, so make them meaningful
2. **Provide clear descriptions**: Help annotators understand exactly what to do
3. **Enable keyboard shortcuts**: Improves annotation speed for experienced users
4. **Test your configuration**: Verify the interface works as expected before deployment
5. **Consider annotation quality**: Use required fields and validation where appropriate
6. **Keep it simple**: Avoid overly complex schemas that may confuse annotators

## Examples and Templates

For complete working examples, see the [examples](https://potato-annotation.readthedocs.io/en/latest/example-projects/) directory which contains ready-to-use configurations for various annotation tasks.

### Customizing the Instance Area

If you want to make changes to the instance area, simply edit the corresponding div:

```html
<div id="instance-text" name="instance_text" style="max-width:400px;">
    {{instance | safe}}
</div>
```

This will change the `max-width` of the instance area.
