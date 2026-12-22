# Serving a Trained Model

`potato serve-model` serves a finished [training run](model_training.md) as an
HTTP endpoint on your own machine, and keeps a sample of the requests it
answers as annotation items. People label the sample, and the
[model validation report](model_review.md#scoring-a-model-against-annotators)
measures how the deployed model does on the traffic it actually sees.

```bash
export POTATO_SERVE_KEY=$(openssl rand -hex 16)
potato serve-model config.yaml --run 20261221T143012-a1b2c3 --port 8600
```

```text
Serving run 20261221T143012-a1b2c3 (ultralytics-detect; objects) on
http://127.0.0.1:8600. Keeping 5% of requests at random in
./served/20261221T143012-a1b2c3.
```

The run id is on the Training page. The run must be finished and its model
must be on this machine. The server answers for every scheme the run was
trained on that the labeling engine can score.

Models from the [model zoo](model_zoo.md)
run in the annotator's browser and are not served by this command.

## Options

| Option | Default | Meaning |
|---|---|---|
| `--run` | required | The training run to serve. |
| `--host` | `127.0.0.1` | Address to listen on. Use `0.0.0.0` to serve other machines. |
| `--port` | `8600` | Port. |
| `--api-key-env` | `POTATO_SERVE_KEY` | Environment variable holding the token clients send as `Authorization: Bearer <token>`. Without it the command refuses to start. |
| `--no-auth` | off | Serve without a token. Only with `--host 127.0.0.1`. |
| `--sample-rate` | `0.05` | Share of requests kept at random for people to label. |
| `--low-confidence` | none | Also keep every answer whose confidence is under this. An answer with no confidence is never kept this way. |
| `--max-kept-mb` | `2048` | Stop keeping requests once the kept items and their images reach this size. Requests are still answered; the report's estimates then cover the requests up to that point. |

## The protocol

The server speaks the labeling engine's
[endpoint protocol](../labeling-engine/endpoint-protocol.md):

```bash
curl -H "Authorization: Bearer $POTATO_SERVE_KEY" http://127.0.0.1:8600/v1/info
```

```json
{"model": "ultralytics-detect", "revision": "20261221T143012-a1b2c3:yolov8n-3f2a",
 "run_id": "20261221T143012-a1b2c3", "schemas": ["objects"],
 "served_by": "potato serve-model"}
```

```bash
curl -H "Authorization: Bearer $POTATO_SERVE_KEY" -H "Content-Type: application/json" \
     -d '{"schema": {"name": "objects"},
          "items": [{"id": "cam3-0412",
                     "media": {"mime": "image/jpeg", "base64": "..."}}]}' \
     http://127.0.0.1:8600/v1/predict
```

```json
{"predictions": [{"id": "cam3-0412", "confidence": 0.71,
                  "prediction": [{"type": "bbox", "label": "person",
                                  "bbox": [0.12, 0.30, 0.08, 0.21], "confidence": 0.71}]}],
 "revision": "20261221T143012-a1b2c3:yolov8n-3f2a"}
```

An item has `text`, `data` (any other fields the model reads) and, for an
image model, `media` with the image's bytes as PNG, JPEG, WebP or GIF. The
server reads only the bytes a request sends. Every value in `data` is treated
as text, never as a file path, a `/media/` file or an address (a screenshot
named in an agent step, an audio file in a transcript), and media fields in
it are dropped, so a request cannot make the server read a file of its own
or fetch an address. Models
that read other media, such as audio or point clouds, cannot be sent it this
way. At most 64 items go in one request. `schema` may be left out when the
run serves one scheme.

Another Potato study can label with the served model through an
[`endpoint` source](../labeling-engine/endpoint-protocol.md), with
`revision` set to the one `/v1/info` reports.

## Keeping a sample of requests

Each answered request is kept as an item when either:

- a random draw, made before the answer is looked at, falls under
  `--sample-rate` (the audit); or
- the answer's confidence is under `--low-confidence`, when that is set.

A kept item is the request's text and data, the uploaded image (saved under
the media directory, in `served/<run>/`, and shown as
`/media/served/<run>/...`), the model's answer as a prelabel in
`predictions`, and a `_served` record. Images of requests that are not kept
are never written. Kept items are marked as from an outside sender, so the
annotation page shows their fields as text, as it does for traces sent from
an agent framework, and a `/media/` reference or inline image in a request's
data is removed from the kept copy. Kept images are served like the rest of
the media directory, to anyone who can open the annotation site: every
annotator of the project can see them.

```json
{"id": "served-3f9c1a2b7d4e-cam3-0412", "image": "/media/served/20261221T143012-a1b2c3/9b1e....jpg",
 "predictions": {"objects": [...], "confidence": 0.71},
 "_served": {"run_id": "20261221T143012-a1b2c3", "revision": "20261221T143012-a1b2c3:yolov8n-3f2a",
             "stratum": "audit", "inclusion_prob": 0.05, "request_id": "3f9c1a2b7d4e",
             "client_id": "cam3-0412", "confidence": 0.71, "received_at": 1766400000.0}}
```

Kept items are appended to `served/<run>/served-<YYYYMMDD>.jsonl` under the
task directory, with the request's text as it was sent: nothing is redacted,
so treat the folder as you would the data your model serves. Have the study
pick them up as they arrive:

```yaml
data_directory: served/20261221T143012-a1b2c3
watch_data_directory: true
assignment_strategy: model_review
```

People then correct the prelabels as in any [model review](model_review.md).
In the validation report (`field:predictions`), every scheme with served
items gets a `served` section per model revision:

```json
"served": {"20261221T143012-a1b2c3:yolov8n-3f2a": {
  "n_items": 140, "by_stratum": {"audit": 90, "low_confidence": 50},
  "estimated_requests": 1850.0,
  "weighted_accuracy": 0.91, "audit_accuracy": 0.92, "unweighted_accuracy": 0.83}}
```

`weighted_accuracy` weights each labelled item by one over its chance of
having been kept, so it estimates accuracy over every request, not over the
sample. The low-confidence answers are all kept and the confident ones one
in twenty, so the plain mean (`unweighted_accuracy`) is pulled down by the
doubtful answers. `audit_accuracy` uses the random draws alone.
`estimated_requests` is the number of requests the labelled items stand for.
The figures cover the items people have labelled so far.

## Running it in production

The command uses Werkzeug's threaded server and runs one prediction at a
time. A request builds the model's inputs the way the training run built
them, and the trainer loads its model when it predicts, which for most
trainers is on every request. It suits review sampling and moderate
traffic, not a high-throughput service. Put it behind a reverse
proxy with TLS when it serves other machines.

## Related

- [Model Training](model_training.md)
- [Reviewing Model Output](model_review.md)
- [Serving a model to the labeling engine](../labeling-engine/endpoint-protocol.md)
