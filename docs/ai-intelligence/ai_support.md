# AI Support in Potato

With AI support on, an LLM writes hints, highlights keywords, and suggests labels while the annotator works. It does not reveal an answer; the annotator still decides.

> **Using a HuggingFace model?** See [Using HuggingFace Models in Potato](huggingface_models.md) for the `huggingface` endpoint and OpenAI-compatible `base_url` setup across hints, solo mode, and judge calibration.

## Overview

AI support in Potato offers four main features:

1. **Intelligent Hints**: Provides contextual guidance to help annotators think about the annotation task, with an optional suggested label
2. **Keyword Highlighting**: Identifies and highlights relevant keywords in the text with visual box overlays
3. **Label Rationales**: Generates explanations for why each label might apply to the text, helping annotators understand the reasoning behind different classifications
4. **Label Suggestions**: Visually highlights which labels the AI thinks are most likely (with sparkle indicator on hint)

## Installation

AI provider SDKs are **optional dependencies** — a base Potato install runs
without any of them, and each SDK is only imported when a config selects that
`endpoint_type`. Install the common LLM SDKs (ollama, openai, anthropic,
google-genai) in one step with the `ai` extra:

```bash
pip install "potato-annotation[ai]"
```

Or install just the SDK for your provider (listed per provider below). If a
config selects an endpoint whose SDK is missing, the server reports which
package to install rather than failing at import time.

## Supported LLM Providers

Potato supports multiple LLM providers, allowing you to choose the best option for your needs:

### Cloud-Based Providers
- **OpenAI** (GPT-4, GPT-3.5-turbo, etc.)
- **Anthropic** (Claude models)
- **Google Gemini** (Gemini models)
- **Hugging Face** (Various open models)
- **OpenRouter** (Access to multiple providers)

### Local Providers
- **Ollama** (Local model inference)
- **VLLM** (High-performance local inference)

### Vision Providers
For image annotation tasks, you can use vision-capable models:
- **Ollama Vision** (LLaVA, Qwen-VL, Moondream, etc.)
- **OpenAI Vision** (GPT-4o, GPT-4o-mini)
- **Anthropic Vision** (Claude with vision)
- **YOLO** (Ultralytics YOLO for object detection)

## Model Capabilities and Compatibility

Different AI models have different capabilities. Potato automatically filters which AI assistant buttons are shown based on what each model can do and the type of content being annotated.

### Capability Matrix

| AI Assistant | Text Input | Image Input (VLLM) | Image Input (YOLO) |
|--------------|------------|--------------------|--------------------|
| **Hint** | ✅ Yes | ✅ Yes | ❌ No |
| **Keyword** | ✅ Yes | ❌ No | ❌ No |
| **Rationale** | ✅ Yes | ✅ Yes | ❌ No |
| **Detection** | ❌ No | ⚠️ Limited | ✅ Yes |
| **Pre-annotate** | ❌ No | ⚠️ Limited | ✅ Yes |

**Notes:**
- **Keyword highlighting** is disabled for image content because it requires highlighting specific words in text
- **VLLM detection** is marked as "Limited" because vision language models can describe what they see but their bounding box coordinates are approximate
- **YOLO** excels at precise object detection but cannot generate text explanations

### Endpoint Capabilities

Each AI endpoint declares its capabilities:

| Endpoint Type | Text Gen | Vision | Bbox Output | Keyword | Rationale |
|---------------|----------|--------|-------------|---------|-----------|
| `ollama` | ✅ | ❌ | ❌ | ✅ | ✅ |
| `ollama_vision` | ✅ | ✅ | ❌ | ✅ text only | ✅ |
| `openai` | ✅ | ❌ | ❌ | ✅ | ✅ |
| `openai_vision` | ✅ | ✅ | ❌ | ✅ text only | ✅ |
| `anthropic` | ✅ | ❌ | ❌ | ✅ | ✅ |
| `anthropic_vision` | ✅ | ✅ | ❌ | ✅ text only | ✅ |
| `yolo` | ❌ | ✅ | ✅ | ❌ | ❌ |

"Text only" is decided per item, not per endpoint. A vision model is still a
language model, so on a text item it offers all three assistants; on an image
item the Keyword button is filtered out. The endpoints used to declare no
keyword support at all, which removed the button from text items too and left
only two of the three assistants reachable on a text task.

### Items with both a picture and text

A support ticket with a screenshot, a product photo with a review: the model
should see both. It gets the text from `item_properties.text_key` and the
picture from whichever of these resolves first:

1. `ai_support.image_key`
2. `item_properties.image_key`
3. an `instance_display` field of `type: image`, or failing that the first
   displayed field whose value looks like an image

So a config that already declares its photo through `instance_display` does not
have to name it twice:

```yaml
instance_display:
  fields:
    - {key: body, type: text, label: Ticket}
    - {key: screenshot, type: image, label: Screenshot}
```

Both halves go into the prompt. Sending only the picture is how a hint ends up
written with confidence about the wrong half of the item. A model handed a
stock photo and asked to triage "the export button spins forever" will say it
was given no context and suggest **Other**.

The field may hold an `http(s)` URL, a data URI, or a filename under
`media_directory` — the same forms the `image` display accepts. A local file is
read off disk and sent as base64, so nothing goes over the loopback interface
(which the SSRF guard refuses anyway). A value that is neither a URL nor a file
Potato can find is logged, and the model is asked without the picture — so a
hint that reasons only about the text means checking that log line.

### Best Practices for Visual AI

1. **For image classification with explanations**: Use a vision-capable LLM like `ollama_vision` with Qwen-VL or LLaVA
2. **For precise object detection**: Use `yolo` endpoint
3. **For combined workflows**: Configure both a text endpoint and a visual endpoint

### Visual Endpoint Configuration

You can configure a separate visual endpoint for image/video tasks:

```yaml
ai_support:
  enabled: true
  endpoint_type: "ollama"  # Main endpoint for text
  visual_endpoint_type: "ollama_vision"  # Visual endpoint for images
  ai_config:
    model: "llama3.2"
    include:
      all: true
  visual_ai_config:
    model: "qwen2.5-vl:7b"  # Vision model for images
```

This allows you to use the best model for each type of content.

## Configuration

AI support is configured in your YAML configuration file under the `ai_support` section. The configuration is optional - if not present, AI features will be disabled.

### Basic Configuration Structure

```yaml
ai_support:
  enabled: true
  endpoint_type: "openai"  # or "anthropic", "huggingface", "ollama", "gemini", "vllm", "openrouter" (also spelled "open_router")
  ai_config:
    model: "gpt-4o-mini"
    api_key: "your-api-key-here"
    temperature: 0.7
    max_tokens: 100
    include:
      all: true  # Enable AI for all annotation schemes
  cache_config:
    disk_cache:
      enabled: true
      path: "ai_cache/cache.json"
    prefetch:
      warm_up_page_count: 10  # Pre-generate on startup
      on_next: 5              # Prefetch when navigating forward
      on_prev: 2              # Prefetch when navigating backward
```

### Configuration Options

| Option | Type | Required | Description |
|--------|------|----------|-------------|
| `enabled` | boolean | Yes | Enable/disable AI support |
| `ai_config_file` | string | No | Path to external AI config file (see [External AI Config File](#external-ai-config-file)) |
| `endpoint_type` | string | Yes | The LLM provider to use |
| `ai_config.model` | string | No | Model name (uses provider default if not specified) |
| `ai_config.api_key` | string | Yes* | API key for cloud providers |
| `ai_config.base_url` | string | No | An OpenAI-compatible server to use instead of the vendor's — vLLM, SGLang, LM Studio, llama.cpp, LiteLLM. Setting it also makes `api_key` optional |
| `ai_config.temperature` | float | No | Response randomness (0.0-2.0, default: 0.1). The `anthropic` endpoints do not send it to Claude models newer than 4.6, which reject it |
| `ai_config.max_tokens` | integer | No | Maximum response length (default: 800). The Rationale and Keyword assistants answer for every label at once and need several hundred tokens; below that the reply is cut off and the assistant renders empty |
| `ai_config.include.all` | boolean | No | Enable AI for all annotation schemes (default: false) |
| `ai_config.include.special_include` | object | No | Per-page, per-annotation customization |
| `cache_config.disk_cache.enabled` | boolean | No | Enable disk caching (default: false) |
| `cache_config.disk_cache.path` | string | No* | Path to cache file (required if caching enabled). Entries are keyed on the item, the scheme, the assistant, the model, the prompt and the item's data, so changing any of them asks the model again. Failed requests are never cached |
| `cache_config.prefetch.warm_up_page_count` | integer | No | Pre-generate hints for first N instances on startup |
| `cache_config.prefetch.on_next` | integer | No | Prefetch N instances ahead when navigating forward |
| `cache_config.prefetch.on_prev` | integer | No | Prefetch N instances when navigating backward |

*Required for cloud-based providers. `openai` and `openai_vision` have two other
ways to get one, and validation accepts all three: `OPENAI_API_KEY` in the
environment, or a `base_url` pointing at a self-hosted server, which has no key.
`anthropic`, `huggingface` and `gemini` read neither, so for those it really is
required.

`endpoint_type` accepts `openai`, `anthropic`, `huggingface`, `ollama`,
`gemini`, `vllm`, `openrouter` (or `open_router`), and the vision endpoints
`yolo`, `ollama_vision`, `openai_vision` and `anthropic_vision`. Validation
rejects anything else, including two registered endpoint types:

- The decision models `laya` and `systemone` pick a label but cannot write
  text, and every assistant here writes text. Use them under
  `solo_mode.labeling_models`, as a `solo_mode.confidence_routing` tier, or as
  a `labeling_engine` source with `kind: decision`.
- `sam` and `sam3` are segmentation models, not text endpoints.

Two things about `ai_config` are worth stating because nothing catches them:

- The keys go **inside `ai_config`**, one level deeper than the obvious guess.
  `ai_support.base_url` is ignored, and `validate --strict` says so.
- `include.all` is off by default. Without it every assistant button is absent
  and the page renders an empty AI div, with a clean validation and no warning.

### Assistants in a narrow grid cell

The assistant row is per scheme, so `layout.grid` multiplies it: three
assistants on three schemes is nine buttons, one row per cell. In a cell around
120px wide the row wrapped once per assistant and cost more height than the
question it sat above.

Below 260px of cell width the row shows icons only, on one line. The label stays
in the DOM as the button's accessible name and is on the `title`, so it comes
back on hover and focus. Nothing is hidden from a screen reader, and the icon
keeps a 24x24 target, the WCAG 2.2 AA minimum.

If you are combining `layout.grid` with `include.all`, name the assistants you
want per scheme rather than turning all of them on everywhere.

## Caching and Pre-generation

For better performance, especially with large annotation tasks, Potato can pre-generate AI hints and cache them to disk. This avoids delays when annotators request AI assistance.

### How Caching Works

1. **Startup Warmup**: When Potato starts, it pre-generates AI hints for the first N instances (configured by `warm_up_page_count`)
2. **Look-ahead Prefetch**: When an annotator navigates, hints for upcoming instances are generated in the background
3. **Disk Persistence**: Generated hints are saved to disk, surviving server restarts

### Cache Configuration Example

```yaml
ai_support:
  enabled: true
  endpoint_type: "openai"
  ai_config:
    model: "gpt-4o-mini"
    api_key: "${OPENAI_API_KEY}"
    include:
      all: true
  cache_config:
    disk_cache:
      enabled: true
      path: "annotation_output/ai_cache.json"
    prefetch:
      warm_up_page_count: 20   # Pre-generate first 20 instances
      on_next: 10              # Prefetch 10 ahead when moving forward
      on_prev: 3               # Prefetch 3 behind when moving backward
```

## Multi-Schema Support

AI assistance works with multiple annotation schemes per instance. Each scheme gets its own AI hints and suggestions.

### Enabling AI for Specific Schemes

Use `special_include` to enable AI for specific pages and annotation schemes:

```yaml
ai_support:
  enabled: true
  endpoint_type: "openai"
  ai_config:
    model: "gpt-4o-mini"
    api_key: "${OPENAI_API_KEY}"
    include:
      all: false  # Don't enable for all by default
      special_include:
        # Page 0: Enable hint and keyword for annotation_id 0
        "0":
          "0": ["hint", "keyword"]
        # Page 1: Enable only hint for annotation_id 1
        "1":
          "1": ["hint"]
        # Page 2: Enable all AI types for both annotation schemes
        "2":
          "0": ["hint", "keyword"]
          "1": ["hint", "keyword"]
```

This allows fine-grained control over which instances and annotation schemes receive AI assistance.

## Custom Prompts

### Prompt Template Files

AI prompts are stored in JSON files in `potato/ai/prompt/`. Each file is loaded under its file name without the extension, and each annotation type has its own prompt file:

- `radio.json` - For radio button (single-choice) annotations
- `likert.json` - For Likert scale annotations
- `multiselect.json` - For checkbox (multi-choice) annotations
- `span.json` - For span/highlight annotations
- `slider.json` - For slider annotations
- `select.json` - For dropdown annotations
- `number.json` - For numeric input annotations
- `text.json` - For free-text (`textbox`) annotations
- `image_annotation.json` - For image annotation (visual AI support)
- `video_annotation.json` - For video annotation (visual AI support)
- `option_highlight.json` - For [option highlighting](option_highlighting.md)

### Prompt Structure

Each prompt file contains templates for different AI assistance types:

```json
{
  "hint": {
    "name": "Hint",
    "prompt": "TASK: Generate annotation guidance for single-choice selection.\n\nINPUT DETAILS:\n- Text to annotate: \"${text}\"\n- Annotation task: ${description}\n- Available labels: ${labels}\n\nINSTRUCTIONS:\n1. Analyze the text...",
    "output_format": "default_hint",
    "img": "/static/ai_assistant_img/blub.svg"
  },
  "keyword": {
    "name": "Keyword",
    "prompt": "TASK: Extract words/phrases that relate to each label...",
    "output_format": "default_keyword",
    "img": "/static/ai_assistant_img/highlight.svg"
  },
  "rationale": {
    "name": "Rationale",
    "prompt": "TASK: Generate rationales explaining why each label might apply...",
    "output_format": "default_rationale",
    "img": "/static/ai_assistant_img/question.svg"
  }
}
```

### Available Template Variables

| Variable | Description |
|----------|-------------|
| `${text}` | The text being annotated |
| `${description}` | The annotation task description |
| `${labels}` | Available labels (for classification tasks) |
| `${min_label}` | Minimum label (for Likert/slider) |
| `${max_label}` | Maximum label (for Likert/slider) |
| `${size}` | Scale size (for Likert) |
| `${min_value}` | Minimum value (for slider/number) |
| `${max_value}` | Maximum value (for slider/number) |

### Output Formats

The `output_format` field specifies the expected response structure:

- `default_hint`: Returns `{hint: string, suggestive_choice: string|number}`
- `default_keyword`: Returns `{label_keywords: [{label: string, keywords: [string]}]}`
- `default_rationale`: Returns `{rationales: [{label: string, reasoning: string}]}`

## Provider-Specific Configuration

### OpenAI

```yaml
ai_support:
  enabled: true
  endpoint_type: "openai"
  ai_config:
    model: "gpt-4o-mini"  # or "gpt-4", "gpt-3.5-turbo", etc.
    api_key: "sk-..."
    temperature: 0.7
    max_tokens: 100
```

**Setup:**
1. Get an API key from [OpenAI](https://platform.openai.com/api-keys)
2. Install the OpenAI Python package: `pip install openai`

### Anthropic (Claude)

```yaml
ai_support:
  enabled: true
  endpoint_type: "anthropic"
  ai_config:
    model: "claude-haiku-4-5-20251001"  # the default when model is unset
    api_key: "sk-ant-..."
    temperature: 0.7
    max_tokens: 100
```

**Setup:**
1. Get an API key from [Anthropic](https://console.anthropic.com/)
2. Install the Anthropic Python package: `pip install anthropic`

### Google Gemini

```yaml
ai_support:
  enabled: true
  endpoint_type: "gemini"
  ai_config:
    model: "gemini-2.5-flash"  # the default when model is unset
    api_key: "AIza..."
    temperature: 0.7
    max_tokens: 100
```

**Setup:**
1. Get an API key from [Google AI Studio](https://makersuite.google.com/app/apikey)
2. Install the Google Gen AI SDK: `pip install google-genai`

### Hugging Face

```yaml
ai_support:
  enabled: true
  endpoint_type: "huggingface"
  ai_config:
    model: "meta-llama/Llama-3.2-3B-Instruct"
    api_key: "hf_..."
    temperature: 0.7
    max_tokens: 100
```

**Setup:**
1. Get an API key from [Hugging Face](https://huggingface.co/settings/tokens)
2. Install the Hugging Face Hub package: `pip install huggingface-hub`

### OpenRouter

```yaml
ai_support:
  enabled: true
  endpoint_type: "open_router"
  ai_config:
    model: "openai/gpt-4o-mini"  # Any model available on OpenRouter
    api_key: "sk-or-..."
    temperature: 0.7
    max_tokens: 100
```

**Setup:**
1. Get an API key from [OpenRouter](https://openrouter.ai/)
2. Install requests: `pip install requests`

### Ollama (Local)

```yaml
ai_support:
  enabled: true
  endpoint_type: "ollama"
  ai_config:
    model: "llama3.2"
    temperature: 0.7
    max_tokens: 100
```

**Setup:**
1. Install Ollama from [ollama.ai](https://ollama.ai/)
2. Pull a model: `ollama pull llama3.2`
3. Install the Ollama Python package: `pip install ollama`

### VLLM (Local)

```yaml
ai_support:
  enabled: true
  endpoint_type: "vllm"
  ai_config:
    model: "meta-llama/Llama-3.2-3B-Instruct"
    base_url: "http://localhost:8000"
    api_key: ""  # Optional
    temperature: 0.7
    max_tokens: 100
```

**Setup:**
1. Install VLLM: `pip install vllm`
2. Start a VLLM server:
   ```bash
   vllm serve meta-llama/Llama-3.2-3B-Instruct --host 0.0.0.0 --port 8000
   ```

## Environment Variables

For security, use environment variables for API keys:

```yaml
ai_support:
  enabled: true
  endpoint_type: "openai"
  ai_config:
    model: "gpt-4o-mini"
    api_key: "${OPENAI_API_KEY}"
```

Then set the environment variable:
```bash
export OPENAI_API_KEY="sk-..."
```

## External AI Config File

For better security and portability, you can move endpoint-specific details (API keys, server URLs, model names) into a separate `ai-config.yaml` file. This file is gitignored by default, so secrets and environment-specific URLs never get committed to version control.

### Referencing an external prompt file

Your main `config.yaml` references the external file:

```yaml
# config.yaml - committed to git, no secrets
ai_support:
  enabled: true
  ai_config_file: ai-config.yaml   # Path relative to config.yaml

  ai_config:
    # Non-secret defaults stay here
    temperature: 0.7
    max_tokens: 150
    include:
      all: true
```

The external `ai-config.yaml` provides endpoint details:

```yaml
# ai-config.yaml - gitignored, user/environment-specific
endpoint_type: ollama
model: qwen3:0.6b
base_url: http://localhost:11434
```

### Merge Behavior

When `ai_config_file` is specified:

1. The external YAML file is loaded (path resolved relative to the main config file's directory)
2. `endpoint_type` from the external file sets `ai_support.endpoint_type`
3. All other values from the external file are merged into `ai_support.ai_config`, with external values taking precedence over inline values
4. Environment variable substitution (`${VAR_NAME}`) is applied to both files

This means your inline `ai_config` provides defaults (temperature, max_tokens, include settings) while the external file provides secrets and environment-specific values.

The merge is **flat**. The external file holds `model`, `base_url` and
`api_key` at its top level, as the example above does. Wrapping them in an
`ai_config:` block inside that file produces `ai_config.ai_config`, which
nothing reads: validation passes and the boot fails with "OpenAI API key is
required", which points at the wrong key.

### Fallback Behavior

- **File missing**: If `ai_config_file` is set but the file doesn't exist, AI support is automatically disabled with a warning (the server still starts normally). `potato validate --strict` treats that warning as an error, so a study whose subject is AI assistance cannot pass its own check with the AI off. Ship an `ai-config.yaml.example` beside the config for people to copy.
- **No `ai_config_file`**: Current behavior is unchanged -- everything is read from the inline config
- **Environment variables**: `${VAR_NAME}` syntax works in both files

### Example: Local Ollama

```yaml
# ai-config.yaml
endpoint_type: ollama
model: qwen3:0.6b
```

### Example: Remote vLLM Server

```yaml
# ai-config.yaml
endpoint_type: vllm
model: Qwen/Qwen3-4B
base_url: http://your-gpu-server:8001
```

### Example: OpenAI with Environment Variable

```yaml
# ai-config.yaml
endpoint_type: openai
model: gpt-4o-mini
api_key: ${OPENAI_API_KEY}
```

### Example: Anthropic

```yaml
# ai-config.yaml
endpoint_type: anthropic
model: claude-sonnet-5-5
api_key: ${ANTHROPIC_API_KEY}
```

### Setting Up

All AI-enabled examples include an `ai-config.yaml.example` template. To get started:

```bash
# Copy the template
cp ai-config.yaml.example ai-config.yaml

# Edit with your endpoint details
nano ai-config.yaml
```

The `ai-config.yaml` and `ai-config*.yaml` patterns are in `.gitignore`, so your file will never be accidentally committed.

## Usage in Annotation Interface

When AI support is enabled, annotators will see AI assistance buttons on each annotation scheme:

1. **Hint Button** (lightbulb icon): Click to get contextual guidance
   - Shows a tooltip with the hint text
   - May include a suggested label (highlighted with sparkle indicator on the actual label button)

2. **Keyword Button** (highlight icon): Click to highlight relevant text
   - Draws box overlays around keywords identified by the AI
   - Each keyword is associated with a specific label

3. **Rationale Button** (question mark icon): Click to see reasoning for each label
   - Shows a tooltip with explanations for why each label might apply
   - Provides balanced reasoning for all available labels, helping annotators understand the classification criteria
   - Useful for training annotators or when decisions are difficult

### Visual Indicators

- **Suggested Labels**: When the AI suggests a specific label, it gets highlighted with:
  - An amber/gold border around the label option
  - A subtle pulsing glow effect
  - A sparkle emoji indicator

- **Keyword Highlights**: Text keywords are highlighted with:
  - An amber border box (not a background highlight)
  - A subtle glow effect
  - Hover tooltip showing the AI's reasoning

## Troubleshooting

### Common Issues

1. **"API key is required" error**
   - Ensure you've provided a valid API key for cloud-based providers
   - Check that the API key has the necessary permissions

2. **"Failed to connect" error (Ollama/VLLM)**
   - Verify that Ollama is running: `ollama list`
   - Check that VLLM server is accessible at the configured URL
   - Ensure the model is available: `ollama pull model-name`

3. **"Model not found" error**
   - Verify the model name is correct for your provider
   - For local providers, ensure the model is installed/downloaded

4. **Rate limiting errors**
   - Reduce request frequency
   - Enable caching to reduce API calls
   - Consider using a local provider for high-volume annotation

5. **Keyword highlighting not working**
   - Ensure the span-core.js file is loaded (check browser console)
   - Verify the SpanManager is initialized
   - Check that the text content element exists

6. **"No hint available" / "No rationales available" over a server that answered**

   The model replied, the server returned 200, and the tooltip is empty. Four
   things produce that one symptom, so check them in this order:

   - **`include.all` is missing.** No assistant button is on the page at all.
     Nothing warns about this.
   - **`max_tokens` is too low.** The Rationale and Keyword assistants answer
     for every label at once. Below a few hundred tokens the reply is cut
     mid-object and the salvage step returns a fragment the renderer cannot
     read. The log says "The model hit max_tokens ... so the reply is cut off".
   - **The server ignored the schema.** Check the reply is JSON at all rather
     than prose; a server without constrained decoding answers in whatever
     shape the prompt suggested.
   - **The keys are in the wrong place.** `ai_support.model` is ignored;
     everything about the model goes in `ai_support.ai_config`.
     `validate --strict` names any key it does not recognise.

7. **No assistant buttons appear, and the boot log looked fine**

   The line to look for is "AI endpoint ready (...)". If it says "No AI
   endpoint: assistants will not appear", the endpoint failed to start and the
   reason is in the warning above it.

### Debug Mode

Enable debug mode to see detailed AI request/response logs:

```yaml
debug: true
ai_support:
  enabled: true
  endpoint_type: "openai"
  # ... rest of config
```

## Best Practices

1. **Enable caching**: For production use, always enable disk caching to improve response times
2. **Use warmup**: Set `warm_up_page_count` to pre-generate hints for common starting points
3. **Test thoroughly**: Verify AI responses are helpful but not revealing answers
4. **Monitor costs**: Cloud providers charge per request; caching helps reduce costs
5. **Consider local options**: For high-volume annotation, local providers (Ollama, VLLM) are more cost-effective
6. **Customize prompts**: Edit the JSON prompt files to tailor AI responses to your specific task
7. **Security**: Never commit API keys to version control; use environment variables

## Complete Configuration Example

```yaml
annotation_task_name: Sentiment Analysis with AI Support

data_files:
  - data/reviews.json

item_properties:
  id_key: id
  text_key: text

annotation_schemes:
  - annotation_type: radio
    annotation_id: 0
    name: sentiment
    description: "What is the sentiment of this text?"
    labels: ["positive", "negative", "neutral"]

  - annotation_type: multiselect
    annotation_id: 1
    name: topics
    description: "What topics are discussed?"
    labels: ["product", "service", "price", "quality"]

ai_support:
  enabled: true
  endpoint_type: "openai"
  ai_config:
    model: "gpt-4o-mini"
    api_key: "${OPENAI_API_KEY}"
    temperature: 0.7
    max_tokens: 150
    include:
      all: true  # Enable AI for all annotation schemes
  cache_config:
    disk_cache:
      enabled: true
      path: "annotation_output/ai_cache.json"
    prefetch:
      warm_up_page_count: 20
      on_next: 10
      on_prev: 3
```

That configuration turns on caching, covers several schemas, and pre-generates suggestions for the next few instances so the annotator does not wait on the model.

## LLM Confidence Methods for Active Learning

When using LLM-based active learning, the confidence score drives instance selection quality. Potato supports three confidence elicitation methods:

### Verbalized Confidence (default)

The LLM self-reports confidence on a 1-10 scale in its JSON response. Simple and universally supported.

```yaml
active_learning:
  llm:
    confidence_method: "verbalized"
```

Tian et al. (2023) found that for RLHF-tuned LLMs, verbalized confidence can be surprisingly well-calibrated.

### Logprob Extraction

Extract token-level log probabilities from VLLM/OpenAI-compatible endpoints:

```yaml
active_learning:
  llm:
    confidence_method: "logprobs"
```

Computes the probability of the predicted label: `exp` of the summed logprobs of the tokens that spell it. The rest of the JSON reply (braces, keys, any reasoning) is ignored. Falls back to verbalized confidence if the endpoint doesn't return logprobs or the label can't be found in the reply.

**Requires:** VLLM or OpenAI-compatible endpoint with logprobs support.

### Consistency-Based Confidence

Query the same instance N times with `temperature > 0` and use the agreement rate:

```yaml
active_learning:
  llm:
    confidence_method: "consistency"
    consistency_samples: 3
```

Works with any endpoint (Anthropic, Ollama, etc.) that doesn't support logprobs. Confidence is the share of the `consistency_samples` requests that returned the most common label, so a failed request or a reply without a label counts against it.

### Which Method to Use?

| Method | Pros | Cons | Best For |
|--------|------|------|----------|
| `verbalized` | Universal, simple | Unreliable for some models | Default, quick setup |
| `logprobs` | Most calibrated | Requires logprobs API | VLLM, OpenAI endpoints |
| `consistency` | Works everywhere | N API calls per instance | Anthropic, Ollama |

**References:**
- Tian et al. (2023) "Just Ask for Calibration" — EMNLP 2023
- Xiong et al. (2024) "Can LLMs Express Their Uncertainty?" — ICLR 2024
