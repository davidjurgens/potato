# Visual AI Support for Image and Video Annotation

Potato can pre-label image and video tasks with a vision model: YOLO for object detection, or a vision-language model such as GPT-4o, Claude, or an Ollama vision model.

## Overview

Visual AI support enables:

- **Object Detection**: Detect and locate objects in images with YOLO. The vision-language endpoints do not declare box output, so Detect is not offered with them.
- **Pre-annotation**: On an image, detect every object for human review (YOLO). On a video, split the clip into labelled segments (vision-language model).
- **Classification**: Classify images or regions within images (vision-language models)
- **Hints**: Get guidance without revealing exact locations (vision-language models)
- **Scene Detection**: Identify temporal segments in videos
- **Keyframe Detection**: Find significant moments in videos
- **Object Tracking**: Track objects across video frames

## Supported Endpoints

### YOLO Endpoint
Best for fast, accurate object detection using local inference.

```yaml
ai_support:
  enabled: true
  endpoint_type: "yolo"
  ai_config:
    model: "yolov8m.pt"  # or yolov8n, yolov8l, yolov8x, yolo-world
    confidence_threshold: 0.5
    iou_threshold: 0.45
```

Supported models:
- YOLOv8 (n/s/m/l/x variants)
- YOLO-World (open-vocabulary detection)
- Custom trained models

### Ollama Vision Endpoint
For local vision-language model inference.

```yaml
ai_support:
  enabled: true
  endpoint_type: "ollama_vision"
  ai_config:
    model: "llava:latest"  # or llava-llama3, bakllava, llama3.2-vision, qwen2.5-vl
    base_url: "http://localhost:11434"
    max_tokens: 500
    temperature: 0.1
```

Supported models:
- LLaVA (7B, 13B, 34B)
- LLaVA-LLaMA3
- BakLLaVA
- Llama 3.2 Vision (11B, 90B)
- Qwen2.5-VL
- Moondream

### OpenAI Vision Endpoint
For cloud-based vision analysis using GPT-4o.

```yaml
ai_support:
  enabled: true
  endpoint_type: "openai_vision"
  ai_config:
    api_key: "${OPENAI_API_KEY}"
    model: "gpt-4o"  # or gpt-4o-mini
    max_tokens: 1000
    detail: "auto"  # low, high, or auto
```

### Anthropic Vision Endpoint
For Claude with vision capabilities.

```yaml
ai_support:
  enabled: true
  endpoint_type: "anthropic_vision"
  ai_config:
    api_key: "${ANTHROPIC_API_KEY}"
    model: "claude-sonnet-5-5"
    max_tokens: 1024
```

## Configuration

### Image Annotation with AI Support

```yaml
annotation_schemes:
  - annotation_type: image_annotation
    name: object_detection
    description: "Detect and label objects in the image"
    tools:
      - bbox
      - polygon
    labels:
      - name: "person"
        color: "#FF6B6B"
      - name: "car"
        color: "#4ECDC4"
      - name: "dog"
        color: "#45B7D1"

    # AI Support Configuration
    ai_support:
      enabled: true
      features:
        detection: true       # "Detect" button - find objects
        pre_annotate: true    # "Auto" button - detect all
        classification: false # "Classify" button - classify region
        hint: false           # "Hint" button - needs a vision-language model
        critique: false       # "Review" button - needs a vision-language model

# Global AI configuration
ai_support:
  enabled: true
  endpoint_type: "yolo"
  ai_config:
    model: "yolov8m.pt"
    confidence_threshold: 0.5
```

With `endpoint_type: "ollama_vision"` (or `openai_vision`, `anthropic_vision`) set `hint`, `classification` and `critique` to `true` and `detection` and `pre_annotate` to `false`.

### Which buttons appear

A button appears when its feature is on and the endpoint that answers visual requests can run it. The feature defaults are `detection`, `pre_annotate`, `hint` and `critique` on, `classification` off.

The endpoint is the one set by `visual_endpoint_type`, or `endpoint_type` when no separate visual endpoint is set and that endpoint accepts images. Potato reads that endpoint's declared capabilities when it builds the page and leaves out any button the endpoint cannot run:

| Button | Feature key | YOLO | `ollama_vision`, `openai_vision`, `anthropic_vision` |
|---|---|---|---|
| Detect | `detection` | shown | hidden (no box output) |
| Auto (image) | `pre_annotate` | shown | hidden (no box output) |
| Classify (image) | `classification` | hidden (returns boxes, not a label) | shown |
| Hint | `hint` | hidden (writes no text) | shown |
| Review | `critique` | hidden (cannot explain a verdict) | shown |
| Scenes, Auto, Classify, Keyframes, Track, Hint (video) | see the video example below | hidden | shown where the scheme's `mode` allows |

When `endpoint_type` is a text-only endpoint and `visual_endpoint_type` is not set, Potato picks a visual endpoint on the first request, so which one answers is not known when the page is built. The toolbar then shows every button whose feature is on. The same applies to an unknown endpoint type and to a custom endpoint class with no `CAPABILITIES` declaration.

The toolbar is built from the endpoint's declared capabilities before any endpoint is started. If the endpoint named by `visual_endpoint_type` then fails to start (its package is not installed, an API key is missing, a model file will not load), Potato sends visual requests to `endpoint_type` instead when that endpoint accepts images. The toolbar still shows the buttons for the endpoint that failed, and a button the fallback endpoint cannot run reports an error when clicked. The server log reports "Visual AI endpoint unavailable at startup" with the reason.

### Video Annotation with AI Support

```yaml
annotation_schemes:
  - annotation_type: video_annotation
    name: scene_segmentation
    description: "Segment video into scenes"
    mode: segment
    labels:
      - name: "intro"
        color: "#4ECDC4"
      - name: "action"
        color: "#FF6B6B"
      - name: "outro"
        color: "#45B7D1"

    ai_support:
      enabled: true
      features:
        scene_detection: true     # Detect scene boundaries
        frame_classification: false
        keyframe_detection: false
        tracking: false
        pre_annotate: true        # Auto-segment entire video
        hint: true

ai_support:
  enabled: true
  endpoint_type: "ollama_vision"
  ai_config:
    model: "llava:latest"
    max_frames: 10  # Frames to sample for video analysis
```

#### Which endpoint answers video requests

A `video_annotation` request goes to `visual_endpoint_type` when that is set, and otherwise to `endpoint_type` if that endpoint accepts images. Every video assistant (Scenes, Auto, Classify, Keyframes, Track, Hint) sends frames and expects a JSON answer, so it needs a vision-language model: `ollama_vision`, `openai_vision` or `anthropic_vision`. Neither YOLO nor a text-only model can answer them. With YOLO as the visual endpoint the video toolbar shows none of these buttons, and a request sent to the API anyway is refused with "does not support '...' for video content".

Frames are sampled from the start of the video at `default_video_fps` frames per second (default 1), up to `max_frames` frames (default 10). Both go in the `ai_config` (or `visual_ai_config`) of the endpoint that answers. With the defaults, the model sees the first ten seconds of the video. The video can be an `http(s)` URL or a file in the project's `media_directory`, named by its filename or a `/media/` path.

### Using Different Endpoints for Visual and Text Tasks

You can configure a separate endpoint for visual tasks:

```yaml
ai_support:
  enabled: true
  endpoint_type: "openai"  # For text annotations
  ai_config:
    api_key: "${OPENAI_API_KEY}"
    model: "gpt-4o-mini"

  # Separate visual endpoint
  visual_endpoint_type: "yolo"
  visual_ai_config:
    model: "yolov8m.pt"
    confidence_threshold: 0.5
```

## AI Features

### Detection
Finds objects matching the configured labels and draws suggestion bounding boxes. Suggestions appear as dashed overlays that can be accepted or rejected. It needs an endpoint that outputs boxes (YOLO).

### Pre-annotation (Auto)
On an image, Auto detects every object and adds bounding-box suggestions for review. It needs an endpoint that outputs boxes (YOLO).

On a video, Auto splits the whole clip into labelled segments, the same output as Scene Detection. It needs a vision-language model; YOLO cannot write segments.

### Classification
Classifies a selected region or the entire image. Returns a suggested label with confidence score and reasoning. It needs a vision-language model; YOLO returns boxes, not a label.

On a video (Classify, in `frame` or `combined` mode) the suggested label, confidence and reasoning appear under the toolbar. The model is sent the sampled frames, not only the frame on screen. Classify does not add an annotation.

### Hints
Provides guidance without revealing exact answers. Good for training annotators or when you want human judgment with AI assistance. It needs a vision-language model.

### Scene Detection (Video)
Analyzes video frames to identify scene boundaries and suggests temporal segments with labels.

### Keyframe Detection (Video)
Identifies significant moments in a video that would make good annotation points.

### Object Tracking (Video)
The Track button appears when `features.tracking: true` and the scheme uses `mode: tracking` or `mode: combined`. The model returns a box for each object on each sampled frame where it sees it, and the server converts each frame's index into a time in the video.

Suggested tracks are listed under the toolbar, each with Accept and Reject buttons, and are drawn as dashed boxes on the video near the times of their keyframes. Accept adds the suggestion as a new track with one keyframe for each sampled frame the object was seen on, marked `source: ai` with the model's name; the tracker interpolates between keyframes as it does for drawn ones. Accept All in the toolbar adds every pending track. Boxes from a vision-language model are approximate, so scrub through an accepted track and correct it.

### Critique / Review
Runs the other direction from every feature above: instead of producing
annotations, it reviews the ones already drawn. Each region is cropped with the
annotator's own outline drawn onto it and shown to the model, which says
whether the outlined thing matches its label and whether the outline fits. The
result is a review queue, not canvas overlays, and nothing is applied without a
button press.

Needs a model that can both see and explain. With YOLO as the visual endpoint
the Review button is not rendered, and a request to `/api/critique_annotations`
is refused with HTTP 503 and a message naming the endpoint. See
**[Annotation Critique](annotation_critique.md)** for the full guide.

## Using AI Suggestions

1. Click the AI assistance button (Detect, Auto, Hint, etc.)
2. Wait for suggestions to appear as dashed overlays
3. **Accept a suggestion**: Double-click the suggestion overlay
4. **Reject a suggestion**: Right-click the suggestion overlay
5. **Accept all**: Click "Accept All" in the toolbar
6. **Clear all**: Click "Clear" to remove all suggestions

On a video, segment and keyframe suggestions appear on the timeline and are accepted with Accept All or removed with Clear. Suggested tracks have their own Accept and Reject buttons in the list under the toolbar.

## Requirements

### For YOLO endpoint:
```bash
pip install ultralytics opencv-python
```

### For Ollama Vision:
1. Install Ollama: https://ollama.ai
2. Pull a vision model: `ollama pull llava`
3. Start Ollama server (runs on http://localhost:11434 by default)

### For OpenAI/Anthropic Vision:
- Set API key in environment or config
- Ensure you have access to vision-capable models

## Example Project

See `examples/image/image-ai-detection/config.yaml` for a complete working example.

## Troubleshooting

### "No visual AI endpoint configured"
Ensure you have:
1. Set `ai_support.enabled: true`
2. Set a valid `endpoint_type` that supports vision (yolo, ollama_vision, openai_vision, anthropic_vision)
3. Installed required dependencies for your chosen endpoint

### "Could not find image URL"
The annotation system looks for image URLs in these fields:
- `image`, `image_url`, `img`, `url`, `path`, `src`
- Or in the `text` field if it's a valid image URL

Ensure your data files have the image URL in one of these fields.

### YOLO not detecting expected objects
- Try lowering `confidence_threshold`
- Ensure your labels match YOLO's class names (or use YOLO-World for custom vocabularies)
- Check that the model file exists and is valid

### Ollama Vision errors
- Verify Ollama is running: `curl http://localhost:11434/api/tags`
- Ensure you've pulled a vision model: `ollama list`
- Check model supports vision (llava, bakllava, llama3.2-vision, etc.)

## API Reference

### Get AI Suggestion
```http
GET /api/get_ai_suggestion?annotationId={id}&aiAssistant={type}
```

**Parameters:**
- `annotationId`: Index of the annotation scheme
- `aiAssistant`: Type of assistance (detection, pre_annotate, hint, scene_detection, etc.)

**Response:**
```json
{
  "detections": [
    {
      "label": "person",
      "bbox": {"x": 0.1, "y": 0.2, "width": 0.3, "height": 0.5},
      "confidence": 0.95
    }
  ]
}
```

For hints:
```json
{
  "hint": "Look for objects in the lower right corner",
  "suggestive_choice": "Focus on overlapping regions"
}
```

For video segments:
```json
{
  "segments": [
    {
      "start_time": 0.0,
      "end_time": 5.5,
      "suggested_label": "intro",
      "confidence": 0.85
    }
  ]
}
```

For tracking suggestions, `frame_index` counts the sampled frames from 0 and `time` is where that frame sits in the video, in seconds. Positions whose `frame_index` is not one of the sampled frames are dropped, along with any track left with no positions:
```json
{
  "tracks": [
    {
      "track_id": 1,
      "label": "car",
      "positions": [
        {
          "frame_index": 0,
          "time": 0.0,
          "bbox": {"x": 0.1, "y": 0.2, "width": 0.15, "height": 0.2},
          "confidence": 0.9
        }
      ]
    }
  ]
}
```
