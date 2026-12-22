# Serving a model to the labeling engine

An `endpoint` source asks a model that runs somewhere else: your own model
server, or a service Potato already has a bridge for (Roboflow, a Label Studio
ML backend, CVAT Nuclio, Hugging Face Inference, an OpenAI vision model). The
engine treats its answers like any other source's: it calibrates them,
certifies them against people's labels under the study's contracts, and sends
the items it is not sure of to people.

This page covers the source's options and the two HTTP routes a model server
implements. For a model trained inside Potato, use a [`trained`
source](configuration.md#kind-specific-options) with the run's id instead.

## Configuration

```yaml
labeling_engine:
  enabled: true
  sources:
    - id: my-model
      kind: endpoint
      base_url: https://models.example.org/sentiment
      revision: "2026-12-20"          # the model the server should be serving
      timeout: 60
      options:
        api_key_env: MY_MODEL_TOKEN   # sent as "Authorization: Bearer ..."
  cascade: [my-model]
```

| Key | Default | Meaning |
|---|---|---|
| `base_url` | required | The server. Potato calls `<base_url>/v1/info` and `<base_url>/v1/predict`. |
| `revision` | none | The model revision the server should report, as quoted text (YAML reads an unquoted `1.10` as `1.1`). A server that reports another one is refused, so a new model behind the same address cannot inherit the old one's certificates. Change it to label with the new model: that makes a new labeler, and the old one's contracts go stale. |
| `timeout` | `60` | Seconds per request. |
| `options.api_key_env` | none | Name of the environment variable holding a bearer token. The source's `api_key` works too. |
| `options.batch_size` | `16` (`8` with images) | Items per request. |
| `options.send_media` | on for image schemes | Send each item's image, base64-encoded, named `image.<ext>` rather than by its file name. Only files inside the task directory or the media directory are sent, after following links; an item whose image is a remote URL, or a link to a file elsewhere, gets no image. |
| `options.image_field` | the item's `text_key` | The item field naming the image. |
| `options.protocol` | `potato` | `potato`, or the name of a bridge (below). |

The source labels every scheme type the engine can score: single-choice,
ordinal and multi-label questions, numbers, image boxes and masks, audio and
video segments, 3D cuboids, agent traces and text spans.

Requests that time out, fail to connect, or get a 429 or 5xx answer are
retried (`runtime.retries`, default 2) with backoff. A `Retry-After`, in
seconds or as a date, is waited before the next try, up to 30 seconds. A
redirect is not followed, because it would carry the items to an address the
redaction decision below was not made for: set `base_url` to the final
address.

Errors are stored with the token removed, also from a server's error body
that echoes the request. A user name and password in `base_url` is left out
of errors and of the stored source version. A query string is left out of
errors; the version keeps its keys and values (`?model=b` is another model)
except the values of keys named like a credential (`key`, `api_key`,
`token`, `*_token`, `secret`, `password`, `cookie`, `session`, `code` and the
like), which are recorded as `*`. Only names on that list are recognised: a
credential under another name would be recorded. Options named like a credential are left out the same way. The
version also leaves out `batch_size` and the `*_env` variable names, so
changing them is not a new labeler. Changing anything else is. Put a key in
an environment variable rather than in the URL's path: a path is shown as
it is.

With the engine's `pii_redaction` feature on and a server that is not on
this machine, item text and item data are redacted before they are sent.
Images are sent as they are.

## The protocol

### `GET /v1/info`

```json
{"model": "sentiment-roberta", "revision": "2026-12-20"}
```

Both fields are optional. When `revision` is present and the source sets a
different one, labelling stops with an error naming both. When the source sets
none, the server's revision is logged with a reminder to pin it. A server
without this route still works.

### `POST /v1/predict`

The request:

```json
{
  "schema": {"name": "sentiment", "annotation_type": "radio",
             "labels": ["positive", "negative"],
             "description": "How does the review feel?"},
  "items": [
    {"id": "r-17", "text": "Loved it.", "data": {"id": "r-17", "text": "Loved it."}},
    {"id": "r-18", "text": "Never again.", "data": {"id": "r-18", "text": "Never again."},
     "media": {"name": "r-18.jpg", "mime": "image/jpeg", "base64": "..."}}
  ]
}
```

`data` is the item as loaded from the data file. `media` is present only when
an image is sent.

The answer:

```json
{"predictions": [
  {"id": "r-17", "prediction": "positive", "confidence": 0.93},
  {"id": "r-18", "prediction": "negative"}
]}
```

A bare list of the same objects is accepted too. `confidence` is optional; a
prediction without one gets 0.5, which the engine's calibration then
corrects against people's labels. An item left out of the answer, or with a
`null` prediction, is the model abstaining, and the engine sends it to people.

### Prediction shapes

A prediction is read the way a person's answer is, so it takes the shape the
scheme stores:

| Scheme | Prediction |
|---|---|
| `radio`, `select`, `likert` | A label: `"positive"`, `{"label": "positive", "confidence": 0.9}`, or class probabilities `{"positive": 0.9, "negative": 0.1}`. |
| `multiselect` | A list of labels: `["a", "c"]`, or `{"labels": ["a", "c"]}`. |
| `slider`, `number` | A number: `7.5`, or `{"value": 7.5}`. |
| `image_annotation` | A list of shapes, `{"type": "bbox", "label": "person", "bbox": [x, y, width, height]}` in fractions of the image's width and height, each with an optional `confidence`. |
| `audio_annotation`, `video_annotation` | A list of segments, `{"start": 0.0, "end": 1.5, "label": "speech"}` in seconds. |
| `span` | A list of spans, `{"start": 4, "end": 7, "label": "PER"}` in characters of the item's text. spaCy and Hugging Face pipeline output is read too; see [model review](../ai-intelligence/model_review.md#scoring-a-model-against-annotators). `[]` means no spans. |

A label the scheme does not have is never accepted.

### A minimal server

```python
from flask import Flask, jsonify, request

app = Flask(__name__)


@app.get("/v1/info")
def info():
    return jsonify({"model": "keyword-baseline", "revision": "1"})


@app.post("/v1/predict")
def predict():
    body = request.get_json()
    out = []
    for item in body["items"]:
        positive = "love" in item["text"].lower()
        out.append({"id": item["id"],
                    "prediction": "positive" if positive else "negative",
                    "confidence": 0.8 if positive else 0.6})
    return jsonify({"predictions": out})
```

## Bridges

`options.protocol` can name a training bridge, one of the predict-only
trainers in [model training](../ai-intelligence/model_training.md). The other
options are that bridge's parameters, as on the Training page, merged over
`model_training.trainer_params` for it; a parameter the bridge does not take
is an error. The bridge reads its key from the environment of the process
running the engine (the annotation server, or `potato label`), so set the
variable `api_key_env` names there.

| `protocol` | Service | Schemes |
|---|---|---|
| `roboflow` | Roboflow hosted or self-hosted inference | image boxes and outlines |
| `label-studio-ml` | A Label Studio ML backend | classification, multi-label, spans, image boxes and outlines |
| `cvat-nuclio` | A CVAT Nuclio function | image boxes and outlines |
| `hf-inference` | Hugging Face Inference endpoints | classification, multi-label, spans, boxes |
| `openai-vlm-boxes` | An OpenAI vision model | image boxes |

```yaml
- id: hard-hats
  kind: endpoint
  options:
    protocol: roboflow
    model_id: hard-hats/3
    api_key_env: ROBOFLOW_API_KEY
```

The bridge checks the service once per process, as a training run's first
step does, and predicts on inputs built as a training run's are. Potato
has no price for an endpoint's requests, so the call log records them
unpriced and the engine's `cap_usd` does not limit them; a hosted service
bills for them on its own account.

## Related documentation

- [Labeling engine configuration](configuration.md)
- [Contracts](contracts.md)
- [Model validation](../ai-intelligence/model_review.md#scoring-a-model-against-annotators)
