# Potato Documentation

**Potato** is a **free, open-source, self-hosted annotation and agent-evaluation
platform** for NLP, agentic, and GenAI research. You configure tasks entirely in
YAML — no coding — to annotate text, audio, video, images, documents, and AI agent
traces, and to run a full agent-evaluation loop (programmatic evaluators, versioned
datasets/experiments, automation, CI gating, LLM-as-judge calibration, and a
multi-model arena) as a free alternative to LangSmith, LabelBox, and Braintrust.

It also checks models against people: run a model on your items, have people label
a sample, and Potato reports how often the model is wrong, with the people's
agreement with each other as the ceiling
([validating a model](guides/validate-a-model.md)).

**New here?** Start with the [FAQ](faq.md), the [Glossary](glossary.md), or the
[Quick Start](quick-start.md).

!!! tip "Looking for guides and tutorials?"
    This Read the Docs site is the **complete, version-matched technical reference** —
    every config option, the full HTTP API, and internals. For guided walkthroughs,
    use-cases, and higher-level docs, visit **[potatoannotator.com/docs](https://www.potatoannotator.com/docs?utm_source=readthedocs)**.

---

## Guides

Role-based guides that walk you through Potato for your specific use case:

- [Getting Started Guide](guides/getting-started.md) - First-time setup and your first annotation project
- [Administrator Guide](guides/admin-guide.md) - Managing annotators, quality control, and monitoring
- [Developer Guide](guides/developer-guide.md) - Extending Potato, API integration, and custom schemas
- [Crowdsourcing Guide](guides/crowdsourcing-guide.md) - Running tasks on Prolific and other platforms (for the full list, see [Choosing a Crowdsourcing Platform](deployment/crowdsourcing-platforms.md))
- [Agent Evaluation Guide](guides/agent-evaluation-guide.md) - Evaluating AI agents, coding agents, and web agents
- [AI-Assisted Annotation Guide](guides/ai-assisted-annotation-guide.md) - Using LLMs, active learning, and Solo Mode
- [Content Analysis](guides/content-analysis.md) - Codebooks from a file and intercoder reliability per variable
- [Cultural Domain Analysis](guides/cultural-domain-analysis.md) - Free lists, triad tests, pile sorts and consensus analysis
- [Perceptual Dialectology](guides/perceptual-dialectology.md) - Draw-a-map tasks and overlap heat maps
- [Digital Humanities Formats](guides/digital-humanities.md) - IIIF, W3C Web Annotation, PAGE XML line correction and TEI
- [Camera Traps](guides/camera-traps.md) - Review MegaDetector output; export Camtrap DP and Darwin Core
- [Bioacoustics](guides/bioacoustics.md) - Spectrogram boxes from Raven, Audacity and BirdNET
- [Structural Biology](guides/structural-biology.md) - Marking residues on protein structures
- [Genomics](guides/genomics-variant-review.md) - Reviewing variant calls in igv.js
- [Coming from Ibex and PCIbex](guides/coming-from-ibex.md) - Import an Ibex or PCIbex experiment with its Latin-square lists
- [Coming from jsPsych](guides/coming-from-jspsych.md) - Run a jsPsych timeline inside a Potato study, and what maps to what
- [Coming from Qualtrics](guides/coming-from-qualtrics.md), [REDCap](guides/coming-from-redcap.md), [ODK and KoboToolbox](guides/coming-from-odk.md) and [Network Canvas](guides/coming-from-network-canvas.md) - Import a questionnaire and its logic
- [Linguistic Fieldwork](guides/linguistic-fieldwork.md) - Interlinear glossing with FLEx and Toolbox files

## Getting Started

- [Quick Start](quick-start.md) - Get running in 5 minutes
- [Installing and Running Potato](deployment/installation.md) - Local install, or deploy to AWS, Jetstream2, Hetzner, Fly, Railway, Render, Heroku and more
- [Installation & Usage](deployment/usage.md) - Detailed setup guide
- [Reverse Proxy / URL Prefix](deployment/reverse-proxy.md) - Run behind a path-prefix proxy (`/app1/`)
- [Configuration Reference](configuration/configuration.md) - Complete config options
- [Comparison with Other Tools](comparison.md) - How Potato compares to alternatives

## For Coding Agents

Generated, machine-checkable specs built from the running code — prefer these
over prose when writing a config or calling the API.

- **[Machine-Readable Specs](api-reference/machine_readable.md)** - How to use them, with editor setup and CI validation
- [Config JSON Schema](schemas/potato-config.schema.json) - Every valid `config.yaml` key, all 93 annotation types and 33 display types
- [OpenAPI 3.1 Spec](api-reference/openapi.json) - All 662 HTTP paths, with per-operation auth and config gating
- [llms.txt](llms.txt) - Curated documentation index ([llms.txt standard](https://llmstxt.org))
- [llms-full.txt](llms-full.txt) - Every documentation page inlined into one file

## Annotation Schemas

- **[Choosing the Right Annotation Type](annotation-types/choosing_annotation_types.md)** - Decision guide for selecting the best schema for your task
- [Schema Gallery](annotation-types/schemas_and_templates.md) - All annotation types with examples
- [Instance Display](annotation-types/instance_display.md) - Display images, video, audio, and text separately from annotation collection
- [Conditional Logic](configuration/conditional_logic.md) - Show/hide questions based on prior answers
- [Image Annotation](annotation-types/multimedia/image_annotation.md) - Bounding boxes, polygons, and landmarks
- [Image Annotation Formats](annotation-types/multimedia/image_formats.md) - Import COCO (polygons, RLE masks, crowd regions) with no preprocessing, and export back
- [Deep Zoom & Tiling](annotation-types/multimedia/deep_zoom.md) - Annotate images too large to send to a browser as one file, with masks painted at the source's full resolution and no GPU texture limit
- [3D Medical Volumes](annotation-types/multimedia/volume_annotation.md) - DICOM series and NIfTI in three linked views: brush masks with interpolation, NIfTI and DICOM SEG export
- [Point Cloud Annotation (3D)](annotation-types/spatial/point_cloud.md) - Oriented 3D boxes on lidar: KITTI, PCD, PLY and LAS, converted server-side
- [Calibration and 2D Verification](annotation-types/spatial/calibration.md) - Project 3D boxes into the camera images, so a box is checkable rather than a guess
- [Depth Maps](annotation-types/spatial/depth_maps.md) - 16-bit PNG, NPY, PFM and EXR depth with a near/far window and a readout in metres
- [Embodied Episode Annotation](annotation-types/embodied/episodes.md) - Robot demonstrations: synchronized video, signal lanes, phases, outcomes and dense reward
- [Robot Dataset Formats](annotation-types/embodied/robot_formats.md) - LeRobot v2, RoboMimic/ALOHA HDF5, RLDS/TFDS, and Potato's own manifest
- [Audio Annotation](annotation-types/multimedia/audio_annotation.md) - Audio segmentation with waveform visualization
- [Audio Dialogue](annotation-types/multimedia/audio_dialogue.md) - Podcast/interview turn annotation: speaker bubbles, per-turn audio playback, ratings, spans, and cross-turn linking
- [Video Annotation](annotation-types/multimedia/video_annotation.md) - Frame-by-frame video labeling
- [Tiered Annotation](annotation-types/multimedia/tiered_annotation.md) - ELAN-style hierarchical multi-tier annotation
- [Music Annotation](annotation-types/multimedia/music_annotation.md) - Beats, downbeats, chords, keys and sections, tapped or corrected from a model, scored with mir_eval
- [Transcript Formats](annotation-types/multimedia/transcript_formats.md) - Whisper, subtitles, cloud ASR, TextGrid, and EAF: what Potato reads and how
- [Working with Transcripts](guides/working_with_transcripts.md) - From Whisper output or YouTube subtitles to a running annotation task
- [Triage](annotation-types/triage.md) - Rapid accept/reject/skip data curation interface
- [Entity Linking](annotation-types/text/entity_linking.md) - Link spans to external knowledge bases (Wikidata, UMLS)
- [Coreference Annotation](annotation-types/text/coreference_annotation.md) - Group mentions of the same entity
- [Conversation Tree Annotation](annotation-types/structured/conversation_tree_annotation.md) - Annotate hierarchical conversation structures
- [Format Support](annotation-types/format_support.md) - PDF, Word, code, and spreadsheet annotation
- [Span Linking](annotation-types/text/span_linking.md) - Relationship linking between text spans
- [Interlinear Glossed Text](annotation-types/text/interlinear_gloss.md) - Morpheme segmentation and Leipzig glossing, with FLExText and Toolbox import/export
- [Soft Label](annotation-types/measurement/soft_label.md) - Probability distribution across labels via constrained sliders
- [Confidence Annotation](annotation-types/measurement/confidence_annotation.md) - Pair any annotation with an explicit confidence rating
- [Constant Sum](annotation-types/measurement/constant_sum.md) - Allocate a fixed budget of points across categories
- [Semantic Differential](annotation-types/measurement/semantic_differential.md) - Bipolar adjective scales measuring connotative meaning
- [Ranking](annotation-types/comparison/ranking.md) - Drag-and-drop ordering of items by preference
- [Range Slider](annotation-types/measurement/range_slider.md) - Dual-thumb slider for selecting an acceptable min-max range
- [Hierarchical Multi-Label Selection](annotation-types/structured/hierarchical_multiselect.md) - Select labels from an expandable tree taxonomy
- [Visual Analog Scale (VAS)](annotation-types/measurement/vas.md) - Continuous analog scale for fine-grained magnitude estimation
- [Affect Grid](annotation-types/measurement/affect_grid.md) - Valence and arousal (or any two axes) on one pad, optionally traced while audio or video plays
- [Sensitive Questions](annotation-types/measurement/sensitive_questions.md) - List experiments and randomized response, with prevalence estimates in the export
- [Vocabulary Tests (LexTALE)](annotation-types/measurement/vocabulary_test.md) - Word/nonword decision scored per participant
- [Price Lists](annotation-types/measurement/price_list.md), [BDM Bids](annotation-types/measurement/bdm.md) and [Belief Elicitation](annotation-types/measurement/belief_elicitation.md) - Incentive-compatible elicitation; see [Incentive Payments](advanced/incentives.md)
- [Ego Networks](annotation-types/structured/ego_network.md) - Name generators, interpreters, dyad census and sociogram
- [Free Lists](annotation-types/survey/free_list.md) and [Triad Tests](annotation-types/survey/triad_test.md) - Cultural domain elicitation
- [Maps](annotation-types/spatial/geo_annotation.md) - Points, lines and polygons on a map, as GeoJSON
- [Protein Structures](annotation-types/science/protein_structures.md) - Residue selection in 3Dmol.js or Mol*, with pLDDT colouring
- [Genome Loci](annotation-types/science/genome_loci.md) - A locus in igv.js with reads, calls and features
- [Spectrogram Annotation](annotation-types/multimedia/spectrogram_annotation.md) - Time-frequency boxes on audio
- [Listening Tests](annotation-types/multimedia/listening_tests.md) - MUSHRA, BS.1116, ACR, DCR, CCR, P.835 and ABX audio tests
- [Extractive QA](annotation-types/text/extractive_qa.md) - SQuAD-style answer span highlighting
- [Rubric Evaluation](annotation-types/measurement/rubric_eval.md) - Multi-criteria rubric grid for LLM evaluation
- [Text Edit / Post-Edit](annotation-types/text/text_edit.md) - Inline text editing with diff tracking
- [Cloze](annotation-types/text/cloze.md) - Fill-in-the-blank passages scored against a server-side answer key
- [Error Span (MQM)](annotation-types/text/error_span.md) - Error annotation with typed severity and quality scoring
- [Card Sorting](annotation-types/structured/card_sort.md) - Drag-and-drop grouping of items into categories
- [Conjoint Analysis](annotation-types/comparison/conjoint.md) - Discrete choice between multi-attribute profiles
- [Pairwise Comparison](annotation-types/comparison/pairwise_annotation.md) - Binary or scale-based A/B comparisons
- [Multi-Dimensional Pairwise](annotation-types/comparison/multi_dimensional_pairwise.md) - Compare items on multiple axes simultaneously
- [Best-Worst Scaling](annotation-types/comparison/bws.md) - Select best and worst from tuples
- [Dialogue Annotation](annotation-types/structured/dialogue_annotation.md) - Multi-turn conversation annotation
- [Text Annotation](annotation-types/text/text_annotation.md) - Free-text input and rationale annotation
- [Event Annotation](annotation-types/text/event_annotation.md) - N-ary event structures with triggers and arguments
- [Trajectory Evaluation](agent-evaluation/trajectory_eval.md) - Per-step error annotation for agent traces

## Workflow & Quality

- [Annotation Navigation](workflow/annotation_navigation.md) - Navigation tools and status indicators
- [Task Assignment](advanced/task_assignment.md) - Assignment strategies and configuration
- [Per-Cohort Schemas](advanced/per_cohort_schemas.md) - Show different annotation schemes to different annotator cohorts
- [Heterogeneous Coverage](advanced/heterogeneous_coverage.md) - Single-annotator default with a multi-annotator overlap sample, adaptive boost, per-annotator quotas, and full IAA reporting
- [Diversity Ordering](workflow/diversity_ordering.md) - Embedding-based clustering for diverse item presentation
- [Multi-Document Event Annotation](advanced/multi_document_events.md) - Cross-document events with a 2D corpus map, cluster browser, KNN, and evidence-cited template slots
- [Training Phase](workflow/training_phase.md) - Annotator training and qualification
- [Quality Control](workflow/quality_control.md) - Attention checks and gold standards
- **[Boundary Lab](advanced/boundary_lab.md)** - Counterfactual boundary probing: collect contrast sets during ordinary annotation, capture boundary rationales, and get paraphrase-invariance quality control
- **[Truth Serum](advanced/truth_serum.md)** - Surprisingly-popular scoring: gold-free item verdicts that beat majority vote, plus annotator calibration
- **[Paper Mode](advanced/paper_mode.md)** - One command generates a cut-paste LaTeX dataset report: description, distributions, annotator table, IAA, limitations
- **[Think-Aloud Mode](advanced/think_aloud.md)** - Voice rationales with fully-local STT and rule-based spoken-label commitment; verbatim reasoning streams, no LLM
- **[Pocket Mode](advanced/pocket_mode.md)** - Mobile-first card-stack annotation PWA: thumb-zone labels, swipe navigation, offline queue with auto-sync
- **[Psychometrics](advanced/psychometrics.md)** - Labels with error bars: live IRT (ability + difficulty, no gold, no LLM), information-gain adaptive routing, codebook-bug detection, and pre-study power analysis
- **[Live Collaborative Sessions](advanced/collaborative_sessions.md)** - A team annotates the same items together with one shared answer: live updates on every member's page, follow-the-leader navigation, a per-item change history with undo, personal notes and team discussion
- **[Multiplayer Rooms](advanced/multiplayer_rooms.md)** - Live group annotation: blind-vote norming sessions with a real-time agreement meter and conformity logging, adjudication huddles, and expert shadowing
- [Adjudication](administration/adjudication.md) - Multi-annotator disagreement resolution
- [MACE](advanced/mace.md) - Multi-Annotator Competence Estimation via variational inference
- [Iterative BWS](annotation-types/comparison/iterative_bws.md) - Adaptive Best-Worst Scaling for fine-grained ordinal rankings
- [Category Assignment](advanced/category_assignment.md) - Category-based item assignment
- [Surveyflow](workflow/surveyflow.md) - Pre/post annotation surveys
- **[Experiment Flow](workflow/experiment_flow.md)** - Between-subjects conditions, page branching and screen-outs, counterbalanced page order, randomized question order
- **[Runtime Phases](workflow/runtime_phases.md)** - jsPsych timelines, a headphone check, and tasks on other servers (oTree, Empirica) as pages of a study
- **[jsPsych Phase](workflow/jspsych_phase.md)** - Run a jsPsych timeline as one page of a Potato study, with its data stored and exported
- [Self-Paced Reading](workflow/self_paced_reading.md) - Self-paced reading and the Maze task, with reading times per region
- **[Timed Trials](workflow/timed_trials.md)** - Fixation, stimulus duration, deadlines and key-to-label reaction times on annotation items
- [Annotation Filtering](workflow/annotation_filtering.md) - Filter data based on prior annotations
- [Survey Instruments](advanced/survey_instruments.md) - 58 published questionnaires and demographic modules, each with its licence recorded
- **[QDA Mode](advanced/qda.md)** - Qualitative data analysis workspace: composes codebook + memos + cases + search with single-coder defaults
- [Memos](advanced/memos.md) - Universal annotator notes (instance/span-anchored, private/shared)
- [Search](advanced/search.md) - Universal FTS5 search; admin search + guarded annotator search-and-claim
- [Codebook](advanced/codebook.md) - Universal mutable code set (nested, opt-in per scheme, on-the-fly add)
- [Cases](advanced/cases.md) - Group instances into units of analysis; QDA auto-detect; crosstab integration

## Agent Evaluation

- **[Coding Agent Annotation](agent-evaluation/coding_agent_annotation.md)** - Evaluate agentic coding systems (Claude Code, SWE-Agent, Aider) with diff rendering, PRM annotation, and code review
- **[CoT Process Reward (LLM pre-label + verify)](agent-evaluation/process_reward_cot.md)** - Segment a long chain-of-thought into steps, have an LLM pre-label each step's reward, and have a human verify — fast PRM data collection
- **[VLM Grounding & Pointing](agent-evaluation/vlm_grounding.md)** - Bind referring expressions to regions or points, with an explicit not-present answer, and localize what a caption says that is not there
- **[World-Model & Rollout Evaluation](agent-evaluation/world_model_eval.md)** - Frame-locked video panels; mark the frame where a generated rollout stops making sense, and measure whether annotators agree on *when*
- [Agent Traces](agent-evaluation/agent_traces.md) - Evaluate AI agent traces and trajectories
- [Turn-Level Annotation](agent-evaluation/turn_level_annotation.md) - Bind any rating/tagging/comment schema per-turn with declarative filters (by speaker, agent, step type, tool)
- [Multi-Agent Discussion](agent-evaluation/multi_agent_discussion.md) - Annotate agent-to-agent discussions/debates with agent identity, addressees, reply threading, and consensus tracking
- [Agent Task Recipes](agent-evaluation/agent_task_recipes.md) - Ready-to-run configs: debate judging, plan review, negotiation, safety escalation, context-use annotation
- [Session-Level Scoring](agent-evaluation/session_level_scoring.md) - Group traces by session_id/thread_id and score whole sessions on a dedicated queue page
- [Sub-Agent Run Tree](agent-evaluation/run_tree.md) - Interactive run-hierarchy sidebar for orchestrator traces; bind per-turn schemes to specific sub-agent runs
- [Reviewer Routing + Kanban](agent-evaluation/review_workflow.md) - Route instances to reviewers with first-match rules; track review states on a kanban board with adjudication handoff
- [Three-Pane Trace Eval](agent-evaluation/eval_trace.md) - Reasoning | function calls | final answer side-by-side, for continuous evaluation
- [Trajectory Correction](agent-evaluation/trajectory_correction.md) - Edit traces into SFT/DPO training data
- [Datasets & Experiments](agent-evaluation/datasets_and_experiments.md) - Versioned eval datasets + experiment runs that score outputs over time
- [Programmatic Evaluators](agent-evaluation/evaluators.md) - Trajectory match, tool-use, LLM-judge & heuristic evaluators (Flask-free library)
- [Automation Rules](agent-evaluation/automation_rules.md) - filter→sample→action rules that route incoming items to queues/datasets/evaluators (production→eval loop)
- [CI Evaluation](agent-evaluation/ci_evaluation.md) - pytest plugin to run evals in your suite and gate the build on score-threshold regressions
- [Semantic Curation](agent-evaluation/semantic_curation.md) - embedding search + dynamic slices to find traces by similarity and curate them into datasets
- [LLM-Judge ↔ Human Alignment](agent-evaluation/judge_alignment.md) - Measure & calibrate an LLM judge against human gold (Cohen's κ)
- [Signal-Based Triage Queue](agent-evaluation/triage_queue.md) - Prioritize the queue by a quality signal (errors / low score first)
- [Hotkey Review Mode](guides/hotkey_review_mode.md) - Keyboard-driven review queue with auto-advance on completion
- [Live Agent Interaction](agent-evaluation/live_agent.md) - Observe and interact with a live AI agent in real time
- [Interactive Agent Chat](agent-evaluation/interactive_chat.md) - Annotators chat with an agent through `agent_proxy`, then rate the conversation
- [Model Arena](agent-evaluation/model_arena.md) - Compare N models side by side on one prompt; pick the best, build a win-rate leaderboard (provider-agnostic)
- [Web Agent Annotation](agent-evaluation/web_agent_annotation.md) - Review and create web agent browsing traces

## Labeling Engine

- [Labeling Engine](labeling-engine/overview.md) - Models label the dataset; a blind random sample of human labels certifies which machine labels to accept
- [Contracts](labeling-engine/contracts.md) - Error guarantees, prevalence intervals, no-worse-than-a-person tests, budgets, label distributions
- [Configuration](labeling-engine/configuration.md) - Every `labeling_engine` key
- [CLI, REST API, MCP and SDK](labeling-engine/cli-and-api.md) - `potato label`, `/api/engine/v1`, the `engine_*` tools, `Study`
- [Migration](labeling-engine/migration.md) - From `icl_labeling`, `judge_calibration`, `pre_annotation` and Solo Mode routing

## Solo Mode

- [Solo Mode](solo-mode/solo_mode.md) - Human-LLM collaborative annotation workflow
- [Solo Mode Advanced Features](solo-mode/solo_mode_advanced.md) - Edge case rules, labeling functions, confidence routing
- [Solo Mode Developer Guide](solo-mode/solo_mode_developer_guide.md) - Architecture and extension points

## AI & Intelligence

- [AI Support](ai-intelligence/ai_support.md) - AI-powered label suggestions
- [Using HuggingFace Models](ai-intelligence/huggingface_models.md) - Point AI hints, solo mode, and judge calibration at any HF model
- [Judge Calibration](ai-intelligence/judge_calibration.md) - Auto-label with LLM judges + blind human calibration (accuracy, IAA, ECE)
- [Active Learning](ai-intelligence/active_learning_guide.md) - ML-based prioritization
- [Active Learning Strategies](ai-intelligence/active_learning_strategies.md) - Query strategies reference (BADGE, BALD, hybrid, cold-start)
- [Model Training](ai-intelligence/model_training.md) - Train models on the study's annotations, here or on a GPU server, and publish their predictions as prelabels
- [ICL Labeling](ai-intelligence/icl_labeling.md) - In-context learning for labeling
- [Visual AI Support](ai-intelligence/visual_ai_support.md) - YOLO and vision LLM support for image/video annotation
- [Chat Support](ai-intelligence/chat_support.md) - LLM-powered sidebar for annotator assistance
- [Option Highlighting](ai-intelligence/option_highlighting.md) - AI-assisted highlighting of likely annotation options
- [Decision Models on the Page](ai-intelligence/decision_assist.md) - A calibrated decision model's second look, option sets and reference monitor, and where item text may go
- [Assistance Arms](ai-intelligence/assistance_arms.md) - Compare kinds of AI assistance inside one study
- [Decision-Model Helpers](ai-intelligence/decision_helpers.md) - Rationale check, where to look in long documents, QDA code check, candidate ranking, first-error locator, model promotion, disagreement explainer
- [More Model-Assisted Tools](ai-intelligence/model_assisted_tools.md) - Informative pairs, region label suggestions, span boundary snapping, segment proposals
- [Embedding Visualization](advanced/embedding_visualization.md) - UMAP-based instance similarity dashboard

## Authentication & User Management

- [Users & Collaboration](auth-users/user_and_collaboration.md) - User registration, access control, and collaboration
- [Roles & Permissions (RBAC)](auth-users/roles_and_permissions.md) - Role-based access control: role→permission mapping, per-user and SSO role assignment
- [Password Management](auth-users/password_management.md) - Password security, reset flows, database backend, and shared credentials
- [Passwordless Login](auth-users/passwordless_login.md) - Authentication without passwords
- [SSO & OAuth Authentication](auth-users/sso_authentication.md) - Google, GitHub, and institutional SSO login

## Crowdsourcing

- [Crowdsourcing Guide](deployment/crowdsourcing.md) - Configuring a crowd provider; nine ship, including Prolific, Connect and SONA
- [Choosing a Crowdsourcing Platform](deployment/crowdsourcing-platforms.md) - Prolific, CloudResearch Connect, SONA, Microworkers, Clickworker and others compared
- [MTurk Integration](deployment/mturk_integration.md) - How the MTurk integration worked (MTurk closed September 30, 2026)

## Administration

- [Scaling & Large Datasets](deployment/scaling.md) - How Potato handles big datasets, indexing, memory, and bulk exports
- [Admin Dashboard](administration/admin_dashboard.md) - Monitoring and management
- [Annotator Progress Dashboard](administration/annotator_dashboard.md) - Opt-in, read-only progress view for annotators
- [Behavioral Tracking](advanced/behavioral_tracking.md) - User behavior analytics
- [Keystroke Logging](advanced/keystroke_logging.md) - Content-blind typing dynamics on free-text fields
- [Writing-Process Detection](advanced/writing_process_detection.md) - Tell composed text from transcribed or LLM-pasted text
- [Keystroke Logging Ethics](advanced/keystroke_logging_ethics.md) - IRB, consent, and participant rights
- [Authenticity Paradata](advanced/authenticity_paradata.md) - Page leaves, item copies, external pastes and automation on every task type
- [Annotation History](administration/annotation_history.md) - Tracking annotation changes

## Data & Output

- [Data Format](configuration/data_format.md) - Input and output data formats
- [Export Formats](data-export/export_formats.md) - Export to COCO, YOLO, CoNLL, and more
- [Publishing Datasets](data-export/publishing_datasets.md) - One-click publish to HuggingFace, Zenodo (DOI), or a documented archive with an auto-generated dataset card
- [HuggingFace Hub Export](data-export/huggingface_export.md) - Push annotations to HuggingFace Hub
- [HuggingFace Datasets Integration](data-export/datasets_integration.md) - Load annotations as DatasetDict or DataFrame
- [Remote Data Sources](configuration/remote_data_sources.md) - Load data from S3, Google Drive, Dropbox, URLs, and databases
- [Data Directory](configuration/data_directory.md) - Load data from a directory with optional live watching

## UI & Customization

- [UI Configuration](configuration/ui_configuration.md) - Interface customization
- [Layout Customization](configuration/layout_customization.md) - Custom CSS layouts and styling
- [Form Layout](configuration/form_layout.md) - Grid layout, column spanning, styling, and alignment
- [Multilingual](configuration/multilingual.md) - Localization and RTL support

## Integrations

- [Webhooks](integrations/webhooks.md) - Outgoing webhook notifications for annotation events
- [HuggingFace Spaces](deployment/deploy-huggingface.md) - Deploy Potato on HuggingFace Spaces
- [LangChain Integration](integrations/langchain_integration.md) - Send LangChain agent traces to Potato
- [Tracing SDK (`potato_trace`)](integrations/tracing_sdk.md) - Instrument any agent with `@traceable` to capture runs into Potato (OpenTelemetry interop)

## Tools & Utilities

- [Preview CLI](tools/preview_cli.md) - Preview configs without running server
- [Migration CLI](tools/migration_cli.md) - Upgrade v1 configs to v2
- [Debugging Guide](tools/debugging_guide.md) - Debug flags and troubleshooting
- [Simulator](tools/simulator.md) - Annotation simulation tool
- [Import CLI](tools/import_cli.md) - Turn an existing annotation dataset into a runnable project
- [Importing Surveys](tools/survey_import.md) - Qualtrics, SurveyJS, LimeSurvey, XLSForm, REDCap, Beiwe and Network Canvas questionnaires as survey pages
- [MCP Server](tools/mcp_server.md) - Lets coding agents build tasks, annotate a live study as machine annotators, and operate it
- [API Reference](api-reference/api_reference.md) - REST API endpoints documentation

## Productivity Features

- [Productivity](administration/productivity.md) - Tooltips, shortcuts, and highlights

## Release Notes

- [v2.16.6](releasenotes/v2.16.6.md) - Science Annotation Types, Driving Datasets and Model Validation
- [v2.16.5](releasenotes/v2.16.5.md) - Coding Agent Resume, Publish and SSO Accounts
- [v2.16.4](releasenotes/v2.16.4.md) - Imaging Exports, Science Fixes, Data File Paths
- [v2.16.3](releasenotes/v2.16.3.md) - Machine Rater Panels
- [v2.16.2](releasenotes/v2.16.2.md) - QDA Coding Tools, Required Questions, API Tokens
- [v2.16.1](releasenotes/v2.16.1.md) - Region Classifier Storage, Error Messages
- [v2.16.0](releasenotes/v2.16.0.md) - Calibrated Model Assistance, Medical Imaging, Agent Experiments
- [v2.15.0](releasenotes/v2.15.0.md) - Agents in Live Studies, New Annotation Types and Protocols
- [v2.14.2](releasenotes/v2.14.2.md) - MCP SDK Version Fix
- [v2.14.1](releasenotes/v2.14.1.md) - Security Fixes, Collaborative Sessions and Keyboard Shortcuts
- [v2.14.0](releasenotes/v2.14.0.md) - Model Training: 38 Trainers, GPU Servers and SLURM
- [v2.13.1](releasenotes/v2.13.1.md) - Pairwise Order, Agreement and Export Fixes
- [v2.13.0](releasenotes/v2.13.0.md) - Science Viewers, Scheduled Sessions and Consensus
- [v2.12.3](releasenotes/v2.12.3.md) - Clean Rebuild of 2.12.2
- [v2.12.2](releasenotes/v2.12.2.md) - Security Fixes, Per-Annotator Chats and Paradata Phases
- [v2.12.1](releasenotes/v2.12.1.md) - Display Logic, Export and Listening-Test Fixes
- [v2.12.0](releasenotes/v2.12.0.md) - Experiments, Survey Import and Formats from Other Fields
- [v2.11.1](releasenotes/v2.11.1.md) - Debug Without --host, Image Classifiers and Prelabels After a Restart
- [v2.11.0](releasenotes/v2.11.0.md) - The Labeling Engine
- [v2.10.3](releasenotes/v2.10.3.md) - Agreement, Deploy Button and Pyodide Fixes
- [v2.10.2](releasenotes/v2.10.2.md) - Security, MySQL, Agreement and Packaging Fixes
- [v2.10.1](releasenotes/v2.10.1.md) - Deploy Dry Runs and Price Fixes
- [v2.10.0](releasenotes/v2.10.0.md) - Eight Hosting Platforms, Backups and Text as Image
- [v2.9.4](releasenotes/v2.9.4.md) - Password Reset Fix and Phone Usability
- [v2.9.3](releasenotes/v2.9.3.md) - AI Toolbar Fixes
- [v2.9.2](releasenotes/v2.9.2.md) - Faster Navigation Between Items
- [v2.9.1](releasenotes/v2.9.1.md) - Chat and Gemini Fixes
- [v2.9.0](releasenotes/v2.9.0.md) - Importers, Local Transcription and Provenance
- [v2.8.2](releasenotes/v2.8.2.md) - The Fixes 2.8.1 Said It Had
- [v2.8.1](releasenotes/v2.8.1.md) - Security Fixes (see the correction at the top of the page)
- [v2.8.0](releasenotes/v2.8.0.md) - Vision, and the Statistics to Check It
- [v2.7.1](releasenotes/v2.7.1.md) - Transcripts In, Without the Reformatting (21 input formats, sidecar files, `potato transcripts` CLI)
- [v2.7.0](releasenotes/v2.7.0.md) - Seven New Ways to Annotate (Psychometrics, Multiplayer Rooms, Boundary Lab, Truth Serum, Think-Aloud, Paper Mode, Pocket Mode)
- [v2.6.2](releasenotes/v2.6.2.md) - Agent-Evaluation Differentiation and Multi-Agent & Multimodal Annotation
- [v2.6.1](releasenotes/v2.6.1.md) - Agentic Evaluation Suite (evaluators, datasets/experiments, automation, CI gating, tracing SDK, curation, arena)
- [v2.6.0](releasenotes/v2.6.0.md) - QDA Mode, LLM-as-Judge Calibration & Trajectory Editing
- [v2.4.5](releasenotes/v2.4.5.md) - Validated Refinement, Config Validator & Stability
- [v2.4.4](releasenotes/v2.4.4.md) - Span Annotation Fixes & UX Improvements
- [v2.4.3](releasenotes/v2.4.3.md) - Coding Agent Annotation, Localization & Stability
- [v2.4.1](releasenotes/v2.4.1.md) - Bug Fixes
- [v2.4.0](releasenotes/v2.4.0.md) - Agent Evaluation, AI-Assisted Annotation & Enterprise Integration
- [v2.3.0](releasenotes/v2.3.0.md) - Solo Mode, Agent Workflows & Security Hardening
- [v2.2.0](releasenotes/v2.2.0.md) - Comprehensive Annotation & Export Platform
- [v2.1.0](releasenotes/v2.1.0.md) - Adjudication & Multi-Modal Annotation
- [v2.0.0](releasenotes/v2.0.0.md) - Backend Refactor

## Contributing

- [Contributing Guide](guides/contributing.md) - How to contribute to Potato

---

## Quick Links

| Task | Documentation |
|------|---------------|
| Set up a basic annotation task | [Quick Start](quick-start.md) |
| Choose an annotation type | [Schema Gallery](annotation-types/schemas_and_templates.md) |
| Display images/video with radio buttons | [Instance Display](annotation-types/instance_display.md) |
| Show/hide questions based on answers | [Conditional Logic](configuration/conditional_logic.md) |
| Annotate PDFs, Word docs, or code | [Format Support](annotation-types/format_support.md) |
| Set up SSO/OAuth login | [SSO Authentication](auth-users/sso_authentication.md) |
| Reset a user's password | [Password Management](auth-users/password_management.md) |
| Use a database for user storage | [Password Management](auth-users/password_management.md#database-authentication-backend) |
| Move a study off MTurk | [Choosing a Crowdsourcing Platform](deployment/crowdsourcing-platforms.md#migration-checklist-from-mturk) |
| Configure for Prolific | [Crowdsourcing Guide](deployment/crowdsourcing.md#prolific-integration) |
| Monitor annotation progress | [Admin Dashboard](administration/admin_dashboard.md) |
| Add AI suggestions | [AI Support](ai-intelligence/ai_support.md) |
| Set up quality control | [Quality Control](workflow/quality_control.md) |
| Present items diversely | [Diversity Ordering](workflow/diversity_ordering.md) |
| Debug configuration issues | [Debugging Guide](tools/debugging_guide.md) |
| Create custom visual layouts | [Layout Customization](configuration/layout_customization.md) |
| Rapidly filter/triage data | [Triage](annotation-types/triage.md) |
| Link entities to knowledge bases | [Entity Linking](annotation-types/text/entity_linking.md) |
| Annotate coreference chains | [Coreference Annotation](annotation-types/text/coreference_annotation.md) |
| Annotate conversation trees | [Conversation Tree Annotation](annotation-types/structured/conversation_tree_annotation.md) |
| Navigate efficiently through items | [Annotation Navigation](workflow/annotation_navigation.md) |
| Evaluate AI agent traces | [Agent Traces](agent-evaluation/agent_traces.md) |
| See reasoning, tool calls & answer side-by-side | [Three-Pane Trace Eval](agent-evaluation/eval_trace.md) |
| Edit agent traces into SFT/DPO training data | [Trajectory Correction](agent-evaluation/trajectory_correction.md) |
| Build versioned eval sets & track scores over time | [Datasets & Experiments](agent-evaluation/datasets_and_experiments.md) |
| Score agent outputs programmatically | [Programmatic Evaluators](agent-evaluation/evaluators.md) |
| Capture agent runs from your own code | [Tracing SDK](integrations/tracing_sdk.md) |
| Auto-route incoming traces to queues/datasets/evals | [Automation Rules](agent-evaluation/automation_rules.md) |
| Gate CI on eval-score regressions | [CI Evaluation](agent-evaluation/ci_evaluation.md) |
| Find traces by similarity / curate slices | [Semantic Curation](agent-evaluation/semantic_curation.md) |
| Compare models side by side on a prompt | [Model Arena](agent-evaluation/model_arena.md) |
| Align/calibrate an LLM judge to human labels | [Judge Alignment](agent-evaluation/judge_alignment.md) |
| Auto-label with LLM judges + calibrate blind | [Judge Calibration](ai-intelligence/judge_calibration.md) |
| Use Solo Mode for collaborative annotation | [Solo Mode](solo-mode/solo_mode.md) |
| Export annotations to Parquet | [Export Formats](data-export/export_formats.md#parquet-parquet) |
| Export to COCO/YOLO/CoNLL | [Export Formats](data-export/export_formats.md) |
| Import COCO annotations (RLE masks included) | [Image Annotation Formats](annotation-types/multimedia/image_formats.md) |
| Push annotations to HuggingFace Hub | [HuggingFace Export](data-export/huggingface_export.md) |
| Deploy on HuggingFace Spaces | [HuggingFace Spaces](deployment/deploy-huggingface.md) |
| Run behind a `/app1/` reverse proxy | [Reverse Proxy / URL Prefix](deployment/reverse-proxy.md) |
| Set up webhook notifications | [Webhooks](integrations/webhooks.md) |
| Use LLM chat assistant for annotators | [Chat Support](ai-intelligence/chat_support.md) |
| Evaluate coding agents | [Coding Agent Annotation](agent-evaluation/coding_agent_annotation.md) |
| Review web agent traces | [Web Agent Annotation](agent-evaluation/web_agent_annotation.md) |
| Load data from S3/GDrive/Dropbox | [Remote Data Sources](configuration/remote_data_sources.md) |
| Use pre-built survey instruments | [Survey Instruments](advanced/survey_instruments.md) |
| Set up multilingual interface | [Multilingual](configuration/multilingual.md) |
| Resolve annotator disagreements | [Adjudication](administration/adjudication.md) |
| Label a dataset with models, certified by a human sample | [Labeling Engine](labeling-engine/overview.md) |
| Train a model on your annotations | [Model Training](ai-intelligence/model_training.md) |
| Browse the REST API | [API Reference](api-reference/api_reference.md) |

---

## Example Projects

Ready-to-use example configurations are available in the `examples/` directory:

```bash
# Run a simple radio button example
python potato/flask_server.py start examples/classification/single-choice/config.yaml -p 8000

# Run a custom layout example (content moderation, dialogue QA, medical review)
python potato/flask_server.py start examples/custom-layouts/content-moderation/config.yaml -p 8000
```

See the [examples](https://github.com/davidjurgens/potato/tree/master/examples) directory for more examples, including:

- `classification/` - Classification annotation examples (radio, checkbox, likert, etc.)
- `span/` - Span annotation examples (NER, linking, coreference, etc.)
- `image/` - Image annotation examples
- `video/` - Video annotation examples
- `audio/` - Audio annotation examples
- `advanced/` - Advanced features (conditional logic, quality control, etc.)
- `agent-traces/` - Agent trace evaluation examples (RAG, GUI agents, comparisons)
- `custom-layouts/` - Custom layout examples

---

## Citation

If you use Potato in your research, please cite the **Potato 2.0** paper
([ACL 2026 System Demonstrations](https://aclanthology.org/2026.acl-demo.37/)):

```bibtex
@inproceedings{jurgens-etal-2026-potato,
    title = "Potato 2.0: A Comprehensive Annotation Platform with {AI}-in-the-Loop Support",
    author = "Jurgens, David  and Chen, Michael  and Iyer, Lina",
    booktitle = "Proceedings of the 64th Annual Meeting of the Association for Computational Linguistics (Volume 3: System Demonstrations)",
    month = jul,
    year = "2026",
    address = "San Diego, California, United States",
    publisher = "Association for Computational Linguistics",
    url = "https://aclanthology.org/2026.acl-demo.37/",
    pages = "374--386",
}
```

The original Potato release is described in the **Potato 1.0** paper
([EMNLP 2022 System Demonstrations](https://aclanthology.org/2022.emnlp-demos.33/),
Pei et al., 2022). See the [README](https://github.com/davidjurgens/potato#citation)
for both BibTeX entries.
