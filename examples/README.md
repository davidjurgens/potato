# Potato Annotation Examples

Ready-to-use annotation templates organized by type. Each example is self-contained with its own `config.yaml` and `data/` directory.

## Running an Example

From the repository root:

```bash
python potato/flask_server.py start examples/classification/check-box/config.yaml -p 8000
```

Then open [http://localhost:8000](http://localhost:8000).

For quick debugging (skip login/consent screens):

```bash
python potato/flask_server.py start examples/classification/check-box/config.yaml -p 8000 --debug --debug-phase annotation
```

## Categories

### [classification/](classification/) - Label Selection & Rating

| Example | Description |
|---------|-------------|
| `check-box/` | Multi-label checkbox selection |
| `check-box-dynamic-labels/` | Checkboxes with dynamic label generation |
| `check-box-with-free-response/` | Checkboxes with free text option |
| `single-choice/` | Single-choice radio buttons |
| `likert/` | Likert scale ratings |
| `slider/` | Numeric slider input |
| `two-sliders/` | Multiple slider inputs |
| `multirate/` | Rating matrix (multiple items x scales) |
| `text-box/` | Free text input |
| `best-worst-scaling/` | Best-worst scaling comparison |
| `pairwise-comparison/` | Side-by-side pairwise comparison |
| `pairwise-scale/` | Pairwise comparison with scale rating |
| `llm-preference/` | LLM output preference comparison |
| `dialogue-classification/` | Dialogue-level classification |
| `survey-demo/` | Multi-question survey instrument |

### [span/](span/) - Text Span Annotation

| Example | Description |
|---------|-------------|
| `span-labeling/` | Basic text span highlighting and labeling |
| `span-labeling-with-abbreviations/` | Span labeling with abbreviation expansion |
| `span-required-labeling/` | Required span annotation |
| `multi-span/` | Multiple span types in one task |
| `span-linking/` | Annotate relationships between spans |
| `coreference/` | Coreference chain annotation |
| `entity-linking/` | Entity linking to knowledge base |
| `segmentation/` | Text segmentation |
| `dependency-tree/` | Dependency tree annotation |
| `conversation-tree/` | Conversation tree structure |
| `event-annotation/` | N-ary event annotation |

### [conversation/](conversation/) - Threaded Conversations & ConvoKit

Branching discussions — forum threads, talk pages, mailing lists — where a reply
answers a specific message rather than the one above it. Nesting is derived from
each turn's `reply_to`, so any threaded source works.

| Example | Description |
|---------|-------------|
| `threaded-forum/` | Reply-threaded discussion with whole-thread, per-comment, span, and cross-comment link annotation |
| `convokit-awry/` | [ConvoKit](https://convokit.cornell.edu/) Conversations Gone Awry: thread derailment plus per-comment labels |
| `convokit-politeness/` | ConvoKit Wikipedia Politeness: utterance-level items in the legacy corpus format |
| `convokit-tree/` | One conversation in two views — a branching tree and a flat thread |

The `convokit-*` examples download their corpus on first run (`./setup_data.sh`);
nothing large is committed. See [ConvoKit integration](../docs/integrations/convokit.md).

### [audio/](audio/) - Audio Annotation

| Example | Description |
|---------|-------------|
| `audio-annotation/` | Audio segmentation with waveforms |
| `audio-classification/` | Audio file classification |
| `audio-with-context/` | Audio annotation with text context |
| `tiered-annotation/` | Multi-tier audio annotation |

### [video/](video/) - Video Annotation

| Example | Description |
|---------|-------------|
| `video-annotation/` | Video segment annotation |
| `video-classification/` | Video file classification |
| `video-frame-annotation/` | Frame-by-frame annotation |
| `video-tracking/` | Object tracking in video |
| `mask-propagation/` | Draw once, then let SAM 2 track through an occlusion — needs `python make_clip.py` and ffmpeg |
| `video-as-label/` | Video clips as label options |

### [image/](image/) - Image & Document Annotation

| Example | Description |
|---------|-------------|
| `image-annotation/` | Image region annotation (boxes and polygons) |
| `coco-import/` | Correct imported COCO annotations — polygons, RLE masks, and crowd regions |
| `format-migration/` | The same dataset in COCO, YOLO, Pascal VOC and KITTI, with commands proving all four import to identical geometry |
| `geometry-primitives/` | Every drawing tool side by side, including open polylines and ellipses |
| `image-classification/` | Image classification |
| `image-ai-detection/` | AI-generated image detection |
| `image-vllm-rationale/` | Image annotation with vLLM rationale |
| `annotation-critique/` | A vision model reviews the regions you drew: wrong label, loose boundary, missed object |
| `region-captioning/` | One description per region, with agreement over the captions themselves — needs `python generate_images.py` first |
| `text-prompt-labeling/` | Type what to look for and the browser finds it — Grounding DINO, no GPU; needs `python fetch_images.py` first |
| `deep-zoom/` | Gigapixel images through a tile pyramid, with masks at full source resolution — needs `python generate_image.py` first |
| `pdf-annotation/` | PDF document annotation |
| `pdf-bbox/` | PDF bounding box annotation |
| `document-bbox/` | Document bounding box annotation |

### [spatial/](spatial/) - 3D Point Clouds

| Example | Description |
|---------|-------------|
| `kitti-cuboids/` | Oriented 3D boxes on a lidar scan — KITTI `.bin`, PCD, PLY and LAS all load |
| `depth-eval/` | Review a monocular depth prediction: window, colormap, and the distance under the cursor in metres |

### `embodied/` — robot demonstrations

| Example | What it shows |
|---|---|
| `lerobot-episode/` | Phases, outcome and dense progress reward on a multi-stream robot episode |

### `agent-traces/` — agent and world-model evaluation

| Example | What it shows |
|---|---|
| `world-model-rollouts/` | Frame-locked video panels: mark the frame where a generated rollout stops making sense, pick a winner, judge a counterfactual |

### [advanced/](advanced/) - Complex Features & Workflows

| Example | Description |
|---------|-------------|
| `all-annotation-types/` | Demo of every annotation type |
| `all-phases-example/` | Full workflow with all phases |
| `long-guidelines/` | Where annotator instructions live: instructions phase, collapsible banner, codebook button |
| `conditional-logic/` | Show/hide questions based on answers |
| `multi-modal/` | Multi-modal (text + image) annotation |
| `grid-layout/` | Grid-based annotation layout |
| `option-highlight/` | Dynamic keyword highlighting |
| `triage/` | Annotation triage workflow |
| `adjudication/` | Multi-annotator adjudication |
| `mace-demo/` | MACE aggregation demo |
| `active-learning/` | Active learning prioritization |
| `annotation-telemetry/` | Drawing dynamics: time per shape, zoom behaviour, revision, and AI-suggestion accept latency |
| `quality-control/` | Attention checks and gold standards |
| `mturk-example/` | Amazon MTurk integration |
| `diversity/` | Diversity-based ordering |
| `diversity-test/` | Diversity ordering test |
| `embedding-visualization/` | Embedding space visualization |
| `multi-document-events/` | Cross-document event annotation with a 2D corpus map, cluster browser, KNN, and evidence-cited template slots |
| `kwargs-example/` | Custom keyword arguments |
| `url-data/` | Loading data from URLs |
| `html-annotation/` | HTML content annotation |
| `code-annotation/` | Source code annotation |
| `spreadsheet-annotation/` | Tabular data annotation |

#### Qualitative coding (QDA)

| Example | Description |
|---------|-------------|
| `qda-mode-example/` | Composed QDA workspace: codebook + memos + cases + search via `qda_mode` |
| `codebook-example/` | Mutable, on-the-fly codebook (multiselect scheme) |
| `codebook-invivo-example/` | In-vivo coding: mint a code from a text selection (`i`) |
| `codebook-sidebar/` | Read-only per-label codebook (`codebook_mode: fixed`): definitions, use-when/avoid-when, examples |
| `memos-example/` | Annotator notes (instance/span-anchored, private/shared) |
| `cases-example/` | Group instances into units of analysis; crosstab by case attribute |
| `search-example/` | FTS5 search; admin search + annotator search-and-claim |

### [ai-assisted/](ai-assisted/) - AI/ML Integration

| Example | Description |
|---------|-------------|
| `span-ai-keywords-demo/` | AI-powered keyword suggestions for spans |
| `keyword-highlights/` | Smart keyword highlighting |
| `ollama-ai-demo/` | Local LLM integration via Ollama |

### [custom-layouts/](custom-layouts/) - Layout Customization

| Example | Description |
|---------|-------------|
| `custom-layout-example/` | Basic custom HTML layout |
| `category-assignment/` | Category assignment with custom layout |
| `icl-labeling/` | In-context learning labeling layout |
| `content-moderation/` | Content moderation task layout |
| `dialogue-qa/` | Dialogue QA task layout |
| `medical-review/` | Medical review task layout |

### [testing/](testing/) - Verification & Debug

| Example | Description |
|---------|-------------|
| `verify-span-labeling/` | Span labeling verification tests |
| `verify-format-displays/` | Format display verification |

### [simulator-configs/](simulator-configs/) - User Simulation

| File | Description |
|------|-------------|
| `simulator-random.yaml` | Random annotation behavior |
| `simulator-biased.yaml` | Biased annotation behavior |
| `simulator-ollama.yaml` | LLM-powered simulation via Ollama |

## Paper-Specific Projects

The **[Potato Showcase](https://www.potatoannotator.com/showcase?utm_source=github-examples)** has 500+ worked task designs from many domains, including annotation projects from published research papers.

<!-- BEGIN GENERATED INDEX -->

<!-- Generated by scripts/generate_examples_manifest.py. Do not edit by
     hand; edits are overwritten on the next run. Curated descriptions
     belong in the category sections above this marker. -->

## Complete Index

All 281 examples, generated from the configs themselves.
The `Types` column lists the annotation types each one uses.

### advanced/ (89)

| Example | Task | Types |
|---------|------|-------|
| [`active-learning/`](advanced/active-learning/) | Simple Active Learning Example | `radio` |
| [`active-learning-llm-cold-start/`](advanced/active-learning-llm-cold-start/) | Active Learning with LLM Cold-Start | `radio` |
| [`active-learning-strategies/`](advanced/active-learning-strategies/) | Active Learning Strategies Demo | `radio` |
| [`adjudication/`](advanced/adjudication/) | Sentiment Adjudication Demo | `multiselect`, `radio` |
| [`all-annotation-types/`](advanced/all-annotation-types/) | All Annotation Types Showcase | `likert`, `multirate`, `multiselect`, `number`, `pure_display`, `radio`, `select`, `slider`, `span`, `text` |
| [`all-phases-example/`](advanced/all-phases-example/) | All the Phases Annotations | `multiselect`, `radio`, `slider`, `span`, `text` |
| [`annotation-telemetry/`](advanced/annotation-telemetry/) | Annotation telemetry demo | `image_annotation` |
| [`annotator-progress/`](advanced/annotator-progress/) | Annotator Progress Dashboard Example | `radio` |
| [`authenticity/`](advanced/authenticity/) | authenticity-paradata | `likert`, `radio` |
| [`boundary-probing/`](advanced/boundary-probing/) | Boundary Lab — Politeness | `radio` |
| [`boundary-probing-images/`](advanced/boundary-probing-images/) | Boundary Lab — Scene Setting | `radio` |
| [`cases-example/`](advanced/cases-example/) | Cases Example | `radio` |
| [`chart-review/`](advanced/chart-review/) | Chart Review | `multiselect`, `radio`, `text` |
| [`chemical-structure-correction/`](advanced/chemical-structure-correction/) | Structure recognition check | `chemical_structure`, `radio`, `viewer_selection` |
| [`code-annotation/`](advanced/code-annotation/) | Code Quality Review | `multiselect`, `radio`, `text` |
| [`codebook-document-example/`](advanced/codebook-document-example/) | Codebook Document Example | `multiselect` |
| [`codebook-example/`](advanced/codebook-example/) | Codebook Example | `multiselect` |
| [`codebook-invivo-example/`](advanced/codebook-invivo-example/) | Codebook In-Vivo Example | `span` |
| [`codebook-sidebar/`](advanced/codebook-sidebar/) | Politeness — Codebook Sidebar | `radio` |
| [`collaborative-sessions/`](advanced/collaborative-sessions/) | Collaborative Sessions — News Framing | `multiselect`, `radio`, `span`, `text` |
| [`conditional-logic/`](advanced/conditional-logic/) | Conditional Logic Demo - PII Detection | `multiselect`, `radio`, `slider`, `text` |
| [`cultural-domain/`](advanced/cultural-domain/) | Cultural domain analysis (fruit) | `card_sort`, `triad_test` |
| [`dataset-publishing/`](advanced/dataset-publishing/) | Movie Review Sentiment | `multiselect`, `radio` |
| [`delphi-study/`](advanced/delphi-study/) | Guideline quality Delphi | `radio` |
| [`dialect-map/`](advanced/dialect-map/) | Draw a map: how people talk in Arventa | `geo_annotation` |
| [`diversity/`](advanced/diversity/) | Topic Classification with Diversity Ordering | `radio` |
| [`diversity-test/`](advanced/diversity-test/) | Diversity Ordering Test (100 items, 5 themes) | `radio` |
| [`ego-network/`](advanced/ego-network/) | Personal networks | `ego_network` |
| [`embedding-visualization/`](advanced/embedding-visualization/) | Embedding Visualization Demo | `radio` |
| [`experience-sampling/`](advanced/experience-sampling/) | Daily mood study | `likert`, `radio` |
| [`external-task/`](advanced/external-task/) | Group game and ratings | `likert` |
| [`full-study-skeleton/`](advanced/full-study-skeleton/) | Full Study Skeleton | `likert`, `radio`, `span`, `text` |
| [`gene-model-curation/`](advanced/gene-model-curation/) | Gene model curation | `gene_model` |
| [`graph-annotation/`](advanced/graph-annotation/) | Relation Extraction Review | `graph_annotation` |
| [`grid-layout/`](advanced/grid-layout/) | Grid Layout Demo | `likert`, `multiselect`, `radio`, `text` |
| [`heterogeneous-coverage/`](advanced/heterogeneous-coverage/) | Heterogeneous Coverage Example | `radio`, `span` |
| [`hotkey-review/`](advanced/hotkey-review/) | Hotkey Trace Review | `radio` |
| [`html-annotation/`](advanced/html-annotation/) | Simple HTML as Input Example | `multiselect` |
| [`incentivized-elicitation/`](advanced/incentivized-elicitation/) | Incentivized elicitation | `belief_elicitation` |
| [`jspsych-stroop/`](advanced/jspsych-stroop/) | jsPsych Stroop with word ratings | `radio` |
| [`keystroke-calibration/`](advanced/keystroke-calibration/) | keystroke-calibration | `text` |
| [`keystroke-logging/`](advanced/keystroke-logging/) | keystroke-logging | `radio`, `text` |
| [`kwargs-example/`](advanced/kwargs-example/) | Example for using kwargs | `likert` |
| [`live-database-ingestion/`](advanced/live-database-ingestion/) | live-database-ingestion | `radio`, `text` |
| [`llm-panel-adjudication/`](advanced/llm-panel-adjudication/) | Stance toward a claim (LLM panel demo) | `radio` |
| [`long-guidelines/`](advanced/long-guidelines/) | Politeness — Long Guidelines | `radio` |
| [`mace-demo/`](advanced/mace-demo/) | MACE Competence Estimation Demo | `radio` |
| [`machine-annotators/`](advanced/machine-annotators/) | Gene Function Curation (machine annotators demo) | `radio` |
| [`maze-task/`](advanced/maze-task/) | Maze task | `pure_display` |
| [`mcp-agent-annotator/`](advanced/mcp-agent-annotator/) | Product Review Sentiment (MCP agent demo) | `multiselect`, `radio` |
| [`memos-example/`](advanced/memos-example/) | Memos Example | `radio`, `span` |
| [`mouse-tracking-reading/`](advanced/mouse-tracking-reading/) | Read with the mouse | `cursor_reveal`, `radio` |
| [`mturk-example/`](advanced/mturk-example/) | MTurk Annotation Task | `radio` |
| [`multi-document-events/`](advanced/multi-document-events/) | Cross-Document Disaster Events | `multi_document_event` |
| [`multi-modal/`](advanced/multi-modal/) | Video + Transcript Analysis | `radio`, `span` |
| [`multiplayer-rooms/`](advanced/multiplayer-rooms/) | Multiplayer Rooms — Norming Sarcasm Together | `radio` |
| [`music-score/`](advanced/music-score/) | Phrases and Cadences | `music_score` |
| [`oauth-login/`](advanced/oauth-login/) | OAuth Login Demo | `radio` |
| [`option-highlight/`](advanced/option-highlight/) | Emotion Classification with AI Highlighting | `radio` |
| [`pdf-link-paginated/`](advanced/pdf-link-paginated/) | PDF Linking — Paginated View | `radio` |
| [`pdf-link-scroll/`](advanced/pdf-link-scroll/) | PDF Linking — Scroll View | `radio` |
| [`per-cohort-schemas/`](advanced/per-cohort-schemas/) | Per-Cohort Schemas Example | `radio`, `text` |
| [`phylo-tree-selection/`](advanced/phylo-tree-selection/) | Foreground Branch Selection | `phylo_tree` |
| [`pocket-mode/`](advanced/pocket-mode/) | Pocket — Sentiment Triage | `radio` |
| [`prior-answers/`](advanced/prior-answers/) | Prior Answers — Own Definition | `radio` |
| [`protein-binding-site/`](advanced/protein-binding-site/) | Binding-site residues | `radio`, `viewer_selection` |
| [`psychometrics/`](advanced/psychometrics/) | Psychometrics — Sarcasm with Error Bars | `radio` |
| [`qda-mode-example/`](advanced/qda-mode-example/) | QDA Mode Example | `multiselect`, `span` |
| [`quality-control/`](advanced/quality-control/) | Sentiment Analysis with Quality Control | `radio` |
| [`review-workflow/`](advanced/review-workflow/) | Review Workflow | `radio` |
| [`search-example/`](advanced/search-example/) | Search Example | `radio` |
| [`self-paced-reading/`](advanced/self-paced-reading/) | Self-paced reading | `radio` |
| [`sensitive-questions/`](advanced/sensitive-questions/) | Sensitive questions | `radio` |
| [`sequence-alignment/`](advanced/sequence-alignment/) | Alignment Review | `sequence_alignment` |
| [`showcase/`](advanced/showcase/) | Potato Showcase — Politeness | `radio` |
| [`solo-mode/`](advanced/solo-mode/) | sentiment-solo-demo | `radio` |
| [`spectrum-peak-picking/`](advanced/spectrum-peak-picking/) | Spectrum peak picking | `peak_picking` |
| [`spreadsheet-annotation/`](advanced/spreadsheet-annotation/) | Data Quality Annotation | `multiselect`, `text` |
| [`surveyflow-conditional-logic/`](advanced/surveyflow-conditional-logic/) | SurveyFlow Conditional Logic | `radio` |
| [`think-aloud/`](advanced/think-aloud/) | Think-Aloud — Politeness | `radio` |
| [`time-series-intervals/`](advanced/time-series-intervals/) | Signal intervals | `interval_label` |
| [`timed-trials-lexical-decision/`](advanced/timed-trials-lexical-decision/) | Lexical decision (timed trials) | `radio` |
| [`triage/`](advanced/triage/) | Simple Triage Example | `triage` |
| [`truth-serum/`](advanced/truth-serum/) | Truth Serum — Sarcasm | `radio` |
| [`two-wave-panel/`](advanced/two-wave-panel/) | Attitudes panel | `likert` |
| [`url-data/`](advanced/url-data/) | URL Data Source Demo | `radio` |
| [`variant-review/`](advanced/variant-review/) | Variant call review | `multiselect`, `radio`, `viewer_selection` |
| [`vocabulary-test/`](advanced/vocabulary-test/) | Vocabulary test | `radio` |
| [`web-replay/`](advanced/web-replay/) | Session Replay Review | `web_replay` |

### agent-testing/ (3)

| Example | Task | Types |
|---------|------|-------|
| [`coding-agent-docker-test/`](agent-testing/coding-agent-docker-test/) | Live Coding Agent (Docker sandbox) | `likert`, `radio`, `text` |
| [`coding-agent-live-test/`](agent-testing/coding-agent-live-test/) | Live Coding Agent (subprocess sandbox) | `likert`, `radio`, `text` |
| [`interactive-agent-test/`](agent-testing/interactive-agent-test/) | Interactive Agent Testing | `likert`, `radio`, `text` |

### agent-traces/ (58)

| Example | Task | Types |
|---------|------|-------|
| [`agent-comparison/`](agent-traces/agent-comparison/) | Agent Trace Comparison | `multirate`, `radio`, `text` |
| [`agent-scorecard/`](agent-traces/agent-scorecard/) | Multi-Agent Scorecard | `agent_scorecard` |
| [`agent-trace-evaluation/`](agent-traces/agent-trace-evaluation/) | Agent Trace Evaluation | `likert`, `multiselect`, `radio`, `span`, `text` |
| [`anthropic-evaluation/`](agent-traces/anthropic-evaluation/) | Anthropic Claude Trace Evaluation | `likert`, `radio`, `text` |
| [`automation-loop/`](agent-traces/automation-loop/) | Automation Loop | `radio` |
| [`coding-agent-comparison/`](agent-traces/coding-agent-comparison/) | Coding Agent Comparison | `likert`, `text` |
| [`coding-agent-evaluation/`](agent-traces/coding-agent-evaluation/) | Coding Agent Trace Evaluation | `likert`, `multiselect`, `radio`, `text` |
| [`coding-agent-prm/`](agent-traces/coding-agent-prm/) | Coding Agent PRM Annotation | `process_reward`, `radio` |
| [`coding-agent-review/`](agent-traces/coding-agent-review/) | Coding Agent Code Review | `code_review`, `text` |
| [`complex-annotation/`](agent-traces/complex-annotation/) | Agent Trace Evaluation | `likert`, `radio`, `span`, `text` |
| [`context-attribution/`](agent-traces/context-attribution/) | Agent Context-Use Annotation | `context_attribution`, `likert`, `radio` |
| [`continuous-eval/`](agent-traces/continuous-eval/) | Continuous Agent Evaluation | `likert`, `multiselect`, `radio`, `text` |
| [`cot-process-reward/`](agent-traces/cot-process-reward/) | Chain-of-Thought Process Reward | `process_reward`, `radio` |
| [`debate-judging/`](agent-traces/debate-judging/) | Debate Judging | `consensus_tracking`, `likert`, `radio`, `rubric_eval`, `text` |
| [`emergent-behavior/`](agent-traces/emergent-behavior/) | Emergent Behavior Tagging | `emergent_behavior` |
| [`enterprise-policy/`](agent-traces/enterprise-policy/) | Enterprise Policy Evaluation | `radio` |
| [`experiments/`](agent-traces/experiments/) | Agent Eval — Datasets & Experiments | `radio` |
| [`failure-attribution/`](agent-traces/failure-attribution/) | Multi-Agent Failure Attribution | `failure_attribution`, `radio` |
| [`failure-taxonomy/`](agent-traces/failure-taxonomy/) | Agent Failure-Mode Taxonomy (MAST) | `hierarchical_multiselect`, `radio`, `text` |
| [`gui-trajectory/`](agent-traces/gui-trajectory/) | GUI Agent Trajectory Review | `gui_trajectory` |
| [`handoff-review/`](agent-traces/handoff-review/) | Agent Handoff Review | `handoff_review` |
| [`interaction-graph/`](agent-traces/interaction-graph/) | Agent Interaction Graph | `agent_interaction_graph` |
| [`judge-alignment/`](agent-traces/judge-alignment/) | Judge Alignment | `radio` |
| [`langchain-integration/`](agent-traces/langchain-integration/) | LangChain Agent Evaluation | `likert`, `radio`, `text` |
| [`live-agent-evaluation/`](agent-traces/live-agent-evaluation/) | Live Agent Evaluation | `radio`, `text` |
| [`live-coding-agent/`](agent-traces/live-coding-agent/) | Live Coding Agent Evaluation | `likert`, `process_reward`, `radio`, `text` |
| [`mast-step-tagging/`](agent-traces/mast-step-tagging/) | MAST Step Tagging | `trajectory_eval` |
| [`model-arena/`](agent-traces/model-arena/) | Model Arena | `radio` |
| [`multi-agent-discussion/`](agent-traces/multi-agent-discussion/) | Multi-Agent Discussion Review | `consensus_tracking`, `likert`, `radio`, `text` |
| [`multi-agent-evaluation/`](agent-traces/multi-agent-evaluation/) | Multi-Agent Trace Evaluation | `likert`, `multiselect`, `radio`, `text` |
| [`multi-dim-comparison/`](agent-traces/multi-dim-comparison/) | Multi-Dimensional Agent Comparison | `pairwise` |
| [`multimodal-reasoning/`](agent-traces/multimodal-reasoning/) | Multimodal Reasoning Review | `multimodal_reasoning` |
| [`negotiation-review/`](agent-traces/negotiation-review/) | Negotiation Review | `consensus_tracking`, `likert`, `multiselect`, `radio`, `slider` |
| [`openai-evaluation/`](agent-traces/openai-evaluation/) | OpenAI Trace Evaluation | `likert`, `radio`, `text` |
| [`orchestration-pattern/`](agent-traces/orchestration-pattern/) | Orchestration Pattern | `radio` |
| [`per-turn-binding/`](agent-traces/per-turn-binding/) | Per-Turn Schema Binding | `likert`, `multiselect`, `radio` |
| [`plan-review/`](agent-traces/plan-review/) | Agent Plan Review | `multiselect`, `radio`, `rubric_eval`, `trajectory_edit` |
| [`rag-evaluation/`](agent-traces/rag-evaluation/) | RAG Pipeline Evaluation | `likert`, `radio`, `retrieval_relevance`, `span`, `text` |
| [`redteam-review/`](agent-traces/redteam-review/) | Red-Team Review | `radio` |
| [`safety-escalation/`](agent-traces/safety-escalation/) | Agent Safety Escalation Review | `failure_attribution`, `multiselect`, `radio`, `triage` |
| [`sdk-capture/`](agent-traces/sdk-capture/) | SDK Capture — Agent Traces | `radio` |
| [`semantic-curation/`](agent-traces/semantic-curation/) | Semantic Curation | `radio` |
| [`session-scoring/`](agent-traces/session-scoring/) | Session-Level Scoring | `likert`, `multiselect`, `radio`, `text` |
| [`speech-transcript/`](agent-traces/speech-transcript/) | Speech Transcript Error Tagging | `speech_transcript` |
| [`sub-agent-tree/`](agent-traces/sub-agent-tree/) | Sub-Agent Run Tree | `likert`, `multiselect`, `radio` |
| [`swebench-evaluation/`](agent-traces/swebench-evaluation/) | SWE-bench Patch Evaluation | `likert`, `multiselect`, `radio`, `text` |
| [`table-grid/`](agent-traces/table-grid/) | Table Structure Annotation | `table_grid` |
| [`temporal-grounding/`](agent-traces/temporal-grounding/) | Video Temporal Grounding | `temporal_grounding` |
| [`tool-call-review/`](agent-traces/tool-call-review/) | Tool-Call Review | `tool_call_review` |
| [`tool-contention/`](agent-traces/tool-contention/) | Tool Contention Review | `tool_contention` |
| [`trajectory-correction/`](agent-traces/trajectory-correction/) | Trajectory Correction | `multiselect`, `trajectory_edit` |
| [`trajectory-evaluation/`](agent-traces/trajectory-evaluation/) | Agent Trajectory Evaluation | `trajectory_eval` |
| [`triage-queue/`](agent-traces/triage-queue/) | Trace Triage | `radio` |
| [`visual-agent-evaluation/`](agent-traces/visual-agent-evaluation/) | Visual Agent Evaluation | `likert`, `multiselect`, `radio`, `text` |
| [`voice-interaction/`](agent-traces/voice-interaction/) | Voice Agent Turn-Taking | `voice_interaction` |
| [`web-agent-creation/`](agent-traces/web-agent-creation/) | Web Agent Trace Creation | `likert`, `radio`, `text` |
| [`web-agent-review/`](agent-traces/web-agent-review/) | Web Agent Trace Review | `likert`, `multiselect`, `radio`, `text` |
| [`world-model-rollouts/`](agent-traces/world-model-rollouts/) | World-model rollout evaluation | `rollout_evaluation`, `text` |

### ai-assisted/ (9)

| Example | Task | Types |
|---------|------|-------|
| [`assist-holdout/`](ai-assisted/assist-holdout/) | Review sentiment with a model's suggestion | `radio` |
| [`decision-assist/`](ai-assisted/decision-assist/) | Decision assistance | `radio` |
| [`grounding-eval/`](ai-assisted/grounding-eval/) | Grounding evaluation | `grounding_eval`, `image_annotation` |
| [`judge-calibration/`](ai-assisted/judge-calibration/) | Judge Calibration Demo | `radio` |
| [`keyword-highlights/`](ai-assisted/keyword-highlights/) | Sentiment Analysis with Keyword Highlights | `radio`, `span` |
| [`llm-chat/`](ai-assisted/llm-chat/) | Sentiment Classification with Chat Support | `radio` |
| [`model-training/`](ai-assisted/model-training/) | Review Sentiment (model training demo) | `radio` |
| [`ollama-ai-demo/`](ai-assisted/ollama-ai-demo/) | AI-Assisted Product Review Analysis | `radio` |
| [`span-ai-keywords-demo/`](ai-assisted/span-ai-keywords-demo/) | Span Annotation with AI & Admin Keywords | `span` |

### audio/ (14)

| Example | Task | Types |
|---------|------|-------|
| [`audio-annotation/`](audio/audio-annotation/) | Audio Segmentation Demo | `audio_annotation`, `radio` |
| [`audio-classification/`](audio/audio-classification/) | Audio Classification | `radio` |
| [`audio-dialogue/`](audio/audio-dialogue/) | Podcast Dialogue Annotation | `likert`, `radio`, `span`, `span_link` |
| [`audio-dialogue-sporc/`](audio/audio-dialogue-sporc/) | SPoRC Podcast Dialogue | `likert`, `radio`, `span`, `span_link` |
| [`audio-with-context/`](audio/audio-with-context/) | Audio Segmentation with Context | `audio_annotation` |
| [`bioacoustics-boxes/`](audio/bioacoustics-boxes/) | Bioacoustics: call boxes | `spectrogram_annotation` |
| [`listening-test-mushra/`](audio/listening-test-mushra/) | MUSHRA listening test | `listening_test` |
| [`listening-test-p808/`](audio/listening-test-p808/) | Speech quality (ACR) | `listening_test` |
| [`music-annotation/`](audio/music-annotation/) | Music Annotation: Beats, Chords, Key and Sections | `tiered_annotation` |
| [`record-audio/`](audio/record-audio/) | Say it in context | `record_audio` |
| [`segment-questions/`](audio/segment-questions/) | Interruptions in Consultations | `audio_annotation` |
| [`tap-along/`](audio/tap-along/) | Tap along | `tap_along` |
| [`tiered-annotation/`](audio/tiered-annotation/) | Tiered Annotation Example | `tiered_annotation` |
| [`transcript-formats/`](audio/transcript-formats/) | Transcript Formats | `radio`, `span` |

### classification/ (35)

| Example | Task | Types |
|---------|------|-------|
| [`affect-grid/`](classification/affect-grid/) | Affect Grid (valence and arousal) | `affect_grid` |
| [`best-worst-scaling/`](classification/best-worst-scaling/) | Sentiment Intensity BWS | `bws` |
| [`card-sort/`](classification/card-sort/) | Topic Card Sorting | `card_sort` |
| [`check-box/`](classification/check-box/) | Simple Check Box Example | `multiselect` |
| [`check-box-dynamic-labels/`](classification/check-box-dynamic-labels/) | Simple Check Box Dynamic Labels Example | `multiselect` |
| [`check-box-with-free-response/`](classification/check-box-with-free-response/) | Simple Check Box With Free Response Example | `multiselect` |
| [`cloze-test/`](classification/cloze-test/) | Cloze test | `cloze` |
| [`codebook-content-analysis/`](classification/codebook-content-analysis/) | Headline topics | `hierarchical_multiselect`, `radio` |
| [`confidence-calibrated/`](classification/confidence-calibrated/) | Confidence-Calibrated Sentiment Annotation | `confidence`, `radio` |
| [`conjoint/`](classification/conjoint/) | AI Assistant Preference Study | `conjoint` |
| [`constant-sum/`](classification/constant-sum/) | Constant-Sum Topic Relevance Allocation | `constant_sum` |
| [`dialogue-classification/`](classification/dialogue-classification/) | Dialogue Classification | `multiselect`, `radio` |
| [`error-span/`](classification/error-span/) | MQM Translation Quality Evaluation | `error_span` |
| [`extractive-qa/`](classification/extractive-qa/) | SQuAD-Style Extractive QA | `extractive_qa` |
| [`grid-view/`](classification/grid-view/) | Headline sentiment (grid) | `radio` |
| [`hierarchical-multiselect/`](classification/hierarchical-multiselect/) | Hierarchical Topic Classification | `hierarchical_multiselect` |
| [`iterative-bws/`](classification/iterative-bws/) | Sentiment Intensity (Iterative BWS) | `bws` |
| [`likert/`](classification/likert/) | Simple Likert Scale Example | `likert` |
| [`llm-preference/`](classification/llm-preference/) | LLM Response Quality Comparison | `pairwise`, `text` |
| [`multirate/`](classification/multirate/) | Simple Multirate Example | `multirate` |
| [`ontology-labels/`](classification/ontology-labels/) | Ontology labels: cell types (synthetic sample) | `multiselect`, `radio`, `span` |
| [`pairwise-comparison/`](classification/pairwise-comparison/) | Simple Pairwise Comparison Example | `pairwise` |
| [`pairwise-scale/`](classification/pairwise-scale/) | Pairwise Scale Comparison Example | `pairwise` |
| [`range-slider/`](classification/range-slider/) | Range Slider Formality Assessment | `range_slider` |
| [`ranking/`](classification/ranking/) | Response Quality Ranking | `ranking` |
| [`rubric-eval/`](classification/rubric-eval/) | LLM Response Quality Rubric | `rubric_eval` |
| [`semantic-differential/`](classification/semantic-differential/) | Semantic Differential Word Connotation | `semantic_differential` |
| [`single-choice/`](classification/single-choice/) | Simple Single-Choice Example | `radio` |
| [`slider/`](classification/slider/) | Simple Slider Example | `slider` |
| [`soft-label/`](classification/soft-label/) | Soft Label Sentiment Distribution | `soft_label` |
| [`survey-demo/`](classification/survey-demo/) | Survey Instruments Demo | `likert` |
| [`text-box/`](classification/text-box/) | Simple Text Box Example | `text` |
| [`text-edit/`](classification/text-edit/) | Machine Translation Post-Editing | `text_edit` |
| [`two-sliders/`](classification/two-sliders/) | Two Sliders Example | `slider` |
| [`vas/`](classification/vas/) | VAS Pain Level Rating | `vas` |

### conversation/ (4)

| Example | Task | Types |
|---------|------|-------|
| [`convokit-awry/`](conversation/convokit-awry/) | Conversations Gone Awry | `likert`, `multiselect`, `radio`, `span`, `text` |
| [`convokit-politeness/`](conversation/convokit-politeness/) | Wikipedia Politeness | `likert`, `radio`, `span` |
| [`convokit-tree/`](conversation/convokit-tree/) | Thread Structure and Text | `likert`, `radio`, `span` |
| [`threaded-forum/`](conversation/threaded-forum/) | Threaded Discussion Annotation | `likert`, `radio`, `span`, `span_link`, `text` |

### crowdsourcing/ (6)

| Example | Task | Types |
|---------|------|-------|
| [`connect-example/`](crowdsourcing/connect-example/) | Connect Annotation Task | `radio` |
| [`expert-invites-example/`](crowdsourcing/expert-invites-example/) | Expert Annotation Task | `radio` |
| [`generic-panel/`](crowdsourcing/generic-panel/) | Panel Annotation Task | `radio` |
| [`microworkers-example/`](crowdsourcing/microworkers-example/) | Microworkers Annotation Task | `radio` |
| [`prolific-basic/`](crowdsourcing/prolific-basic/) | Prolific Annotation Task | `radio` |
| [`sona-example/`](crowdsourcing/sona-example/) | SONA Annotation Task | `radio` |

### custom-layouts/ (6)

| Example | Task | Types |
|---------|------|-------|
| [`category-assignment/`](custom-layouts/category-assignment/) | Category-Based Assignment Example | `radio` |
| [`content-moderation/`](custom-layouts/content-moderation/) | Content Moderation Dashboard | `radio`, `text` |
| [`custom-layout-example/`](custom-layouts/custom-layout-example/) | Custom Layout Example | `likert`, `multiselect`, `radio`, `text` |
| [`dialogue-qa/`](custom-layouts/dialogue-qa/) | Customer Service Quality Assessment | `likert`, `multiselect`, `radio`, `text` |
| [`icl-labeling/`](custom-layouts/icl-labeling/) | ICL Labeling Example | `radio` |
| [`medical-review/`](custom-layouts/medical-review/) | Radiology Review | `multiselect`, `radio`, `text` |

### embodied/ (1)

| Example | Task | Types |
|---------|------|-------|
| [`lerobot-episode/`](embodied/lerobot-episode/) | Robot episode review | `episode_annotation`, `text` |

### image/ (25)

| Example | Task | Types |
|---------|------|-------|
| [`annotation-critique/`](image/annotation-critique/) | Annotation review (VLM as judge) | `image_annotation` |
| [`astronomy-real-bogus/`](image/astronomy-real-bogus/) | Transient candidate vetting | `multiselect`, `radio` |
| [`camera-trap-review/`](image/camera-trap-review/) | Camera-trap review | `image_annotation`, `multiselect`, `radio` |
| [`click-reveal/`](image/click-reveal/) | Look, then describe | `click_reveal`, `text` |
| [`coco-import/`](image/coco-import/) | object_detection (imported) | `image_annotation` |
| [`ct-volume/`](image/ct-volume/) | CT volume segmentation | `radio`, `volume_annotation` |
| [`deep-zoom/`](image/deep-zoom/) | Deep-zoom survey annotation | `image_annotation` |
| [`document-bbox/`](image/document-bbox/) | Document Region Annotation | `radio` |
| [`format-migration/`](image/format-migration/) | Format migration | `image_annotation` |
| [`geo-annotation/`](image/geo-annotation/) | Land cover on georeferenced images | `geo_annotation` |
| [`geometry-primitives/`](image/geometry-primitives/) | Geometry Primitives | `image_annotation` |
| [`iiif-manifest/`](image/iiif-manifest/) | IIIF manifest (two folios) | `image_annotation` |
| [`image-ai-detection/`](image/image-ai-detection/) | AI-Assisted Object Detection | `image_annotation` |
| [`image-annotation/`](image/image-annotation/) | Object Detection Demo | `image_annotation`, `radio` |
| [`image-classification/`](image/image-classification/) | Image Classification | `radio` |
| [`image-vllm-rationale/`](image/image-vllm-rationale/) | Image Classification with AI Rationales | `image_annotation`, `multiselect`, `radio` |
| [`interactive-segmentation/`](image/interactive-segmentation/) | Interactive segmentation | `image_annotation` |
| [`multichannel-microscopy/`](image/multichannel-microscopy/) | Multichannel microscopy | `microscopy` |
| [`object-attributes/`](image/object-attributes/) | Object attributes | `image_annotation` |
| [`pdf-annotation/`](image/pdf-annotation/) | PDF Entity Annotation | `span` |
| [`pdf-bbox/`](image/pdf-bbox/) | PDF Layout Annotation | `radio`, `text` |
| [`region-captioning/`](image/region-captioning/) | Region captioning | `image_annotation`, `region_caption` |
| [`text-prompt-labeling/`](image/text-prompt-labeling/) | Text-prompt labelling | `image_annotation` |
| [`whole-slide/`](image/whole-slide/) | Whole-slide annotation | `image_annotation` |
| [`zooniverse-aggregation/`](image/zooniverse-aggregation/) | Penguin count (imported) | `image_annotation`, `multiselect`, `radio` |

### labeling-engine/ (3)

| Example | Task | Types |
|---------|------|-------|
| [`agent-trace-judge/`](labeling-engine/agent-trace-judge/) | engine-agent-trace-judge | `radio` |
| [`image-objects-and-people/`](labeling-engine/image-objects-and-people/) | engine-image-objects | `image_annotation`, `radio` |
| [`text-certified-sentiment/`](labeling-engine/text-certified-sentiment/) | engine-certified-sentiment | `radio` |

### plugins/ (1)

| Example | Task | Types |
|---------|------|-------|
| [`counter/`](plugins/counter/) | Plugin example - counting people | `counter`, `radio` |

### span/ (12)

| Example | Task | Types |
|---------|------|-------|
| [`conversation-tree/`](span/conversation-tree/) | Conversation Tree Evaluation | `tree_annotation` |
| [`coreference/`](span/coreference/) | Coreference Annotation Demo | `coreference`, `span` |
| [`dependency-tree/`](span/dependency-tree/) | Dependency Tree Annotation | `span`, `span_link` |
| [`entity-linking/`](span/entity-linking/) | Entity Linking Example | `span` |
| [`event-annotation/`](span/event-annotation/) | Event Annotation Example | `event_annotation`, `span` |
| [`interlinear-gloss/`](span/interlinear-gloss/) | Interlinear glossing (Latin, illustrative) | `interlinear_gloss` |
| [`multi-span/`](span/multi-span/) | Multi-Span Annotation Example | `span` |
| [`segmentation/`](span/segmentation/) | Image Segmentation Demo | `image_annotation` |
| [`span-labeling/`](span/span-labeling/) | Simple Highlighting Example | `span` |
| [`span-labeling-with-abbreviations/`](span/span-labeling-with-abbreviations/) | Simple Highlighting Example | `span` |
| [`span-linking/`](span/span-linking/) | Span Linking Example | `span`, `span_link` |
| [`span-required-labeling/`](span/span-required-labeling/) | Simple Highlighting Example | `span` |

### spatial/ (3)

| Example | Task | Types |
|---------|------|-------|
| [`depth-eval/`](spatial/depth-eval/) | Depth prediction review | `multiselect`, `radio`, `text` |
| [`kitti-cuboids/`](spatial/kitti-cuboids/) | Lidar 3D boxes | `spatial_annotation`, `text` |
| [`lidar-sequence/`](spatial/lidar-sequence/) | Lidar sequence tracking | `spatial_annotation` |

### testing/ (2)

| Example | Task | Types |
|---------|------|-------|
| [`verify-format-displays/`](testing/verify-format-displays/) | Format Display Verification | `radio`, `text` |
| [`verify-span-labeling/`](testing/verify-span-labeling/) | Span Labeling Verification | `span` |

### text/ (2)

| Example | Task | Types |
|---------|------|-------|
| [`htr-line-correction/`](text/htr-line-correction/) | HTR line correction | `text_edit` |
| [`math-proof-grading/`](text/math-proof-grading/) | Math Proof Grading | `cloze`, `math_input`, `process_reward`, `radio` |

### video/ (8)

| Example | Task | Types |
|---------|------|-------|
| [`mask-propagation/`](video/mask-propagation/) | Track through an occlusion | `video_annotation` |
| [`polygon-tracking/`](video/polygon-tracking/) | Polygon Tracking | `video_annotation` |
| [`video-annotation/`](video/video-annotation/) | Simple Video as Input Example | `multiselect` |
| [`video-as-label/`](video/video-as-label/) | Simple Video as Label Example | `multiselect` |
| [`video-classification/`](video/video-classification/) | Video Classification | `multiselect`, `radio` |
| [`video-frame-annotation/`](video/video-frame-annotation/) | Video Frame Annotation Example | `video_annotation` |
| [`video-player/`](video/video-player/) | Video Player | `radio`, `video` |
| [`video-tracking/`](video/video-tracking/) | Simple Video Object Tracking | `video_annotation` |

<!-- END GENERATED INDEX -->
