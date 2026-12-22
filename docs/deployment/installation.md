# Installing and Running Potato

You can run Potato on your own machine, on a server you rent, or on a hosting
platform. This page helps you pick one, and then sends you to the page for that
option.

## Choosing a target

| Situation | Use | Cost |
|---|---|---|
| Trying Potato, building a task | [Install it locally](#on-your-own-machine) | free |
| Showing a pilot to a few people for an afternoon | [`potato share`](deploy-share.md) | free |
| A study, and you have an AWS account | [`--provider aws`](deploy-aws.md) (Lightsail) | $12/month |
| A study, US academic with no budget | [`--provider openstack --cloud jetstream2`](deploy-openstack.md) | free with an ACCESS allocation |
| A study, as cheaply as possible | [`--provider hetzner`](deploy-vps.md) | about €6/month |
| A study, and you would rather not run a server | [`--provider fly`](deploy-fly.md) or [`--provider railway`](deploy-railway.md) | $6–20/month |
| Annotators deploy their own copy from a link | [A deploy button](deploy-buttons.md) | depends on the host |
| Your institution gives you a server | [Docker](docker.md) and a [reverse proxy](reverse-proxy.md) | — |

On AWS, use Lightsail (`--provider aws`): it has a flat monthly price that
includes the IPv4 address and the disk, and the only permissions it needs are
`lightsail:*` and `sts:GetCallerIdentity`. New AWS accounts get $100–200 of credit, which covers several
months of it. [The AWS page](deploy-aws.md) also covers EC2 and ECS, and when
you might want them instead.

## On your own machine

Potato needs Python 3.9 or newer. The published image uses 3.11.

```bash
pip install potato-annotation
potato --version
```

To use the latest code instead of the latest release:

```bash
git clone https://github.com/davidjurgens/potato.git
cd potato
pip install -e .
```

A server you run yourself that backs up to HuggingFace or S3 (see
[Backups](deploy-backups.md)) or signs people in with SSO needs the `hosting`
extra (`huggingface_hub`, `boto3`, Authlib):

```bash
pip install 'potato-annotation[hosting]'
```

### Optional extras

A plain install runs the annotation server and the admin pages, including
agreement scores and `sklearn-text` training. The features below need an
extra, and import its libraries only when they are used. Several extras go in one command: `pip install 'potato-annotation[ai,formats]'`.

| Extra | For |
|---|---|
| `ai` | LLM label suggestions and the chat assistant: the OpenAI, Anthropic, Ollama and Gemini clients |
| `formats` | PDF, Word, Markdown, code and Excel source documents |
| `text-image` | Pillow, for [`text_as_image`](../advanced/text_as_image.md). In the Docker image it also adds the DejaVu Sans font |
| `export` | Parquet export |
| `viz` | UMAP for the embedding visualization |
| `auth` | Google, GitHub and OIDC sign-in (Authlib) |
| `saml` | SAML sign-in. Needs the system's libxmlsec1 |
| `hosting` | Backups to HuggingFace or S3, and SSO, on a server you run |
| `deploy`, `deploy-aws`, `deploy-openstack` | `potato deploy` to a VM provider, to AWS, or to OpenStack clouds such as Jetstream2 |
| `huggingface` | HuggingFace Hub and `datasets` |
| `publish` | Dataset publishing to HuggingFace, with Parquet |
| `s3`, `gcs`, `azure` | Data sources in S3, Google Cloud Storage or Azure Blob Storage |
| `db` | SQL data sources (SQLAlchemy; install the database driver separately) |
| `mysql` | The MySQL user-state backend |
| `langchain` | The LangChain integration |
| `otel` | OTLP/protobuf on the [trace ingest endpoint](../integrations/tracing_sdk.md#live-otlp-openinference-ingest-endpoint); OTLP/JSON needs nothing extra |
| `fiftyone` | The FiftyOne annotation backend |
| `mcp` | The MCP server for coding agents (`potato mcp`) |
| `preview` | `potato preview --screenshot` (Playwright) |
| `agent` | `mcp` and `preview` together |
| `transcribe` | Local speech-to-text and speaker diarization |
| `wsi` | Whole-slide images (SVS, NDPI, MRXS, pyramidal TIFF) |
| `volumes` | DICOM series (including compressed ones, through GDCM) and NIfTI, MGZ, NRRD, MetaImage, Analyze and MINC volumes |
| `deid-ocr` | `potato deid --ocr`, which reads text in DICOM pixels with Presidio. Needs the Tesseract binary |
| `deid-text` | `potato deid --scan-text`, which reads free-text DICOM values with Presidio's analyzer |
| `deid-pf` | `potato deid --privacy-filter`, which adds the OpenAI Privacy Filter model to `--ocr` and `--scan-text`. Pulls torch and transformers; the model (about 2.8 GB) downloads on first use |
| `microscopy` | OME-Zarr and OME-TIFF |
| `chemistry` | RDKit, for grading chemical structures and InChI in the export |
| `astro` | FITS images |
| `signals` | WFDB records, Parquet sensor tables, DICOM ECG waveforms and MATLAB v7.3 EEGLAB files for time series |
| `spectra` | mzML mass spectra |
| `geo` | GeoTIFFs in a projected CRS (UTM, a national grid), reprojected with pyproj for the `image_geojson` export and geo training, and GeoTIFF pixels for geo training (tifffile) |
| `lidar` | LAZ point clouds (laspy with the lazrs backend); also installs the MCAP and ROS 2 message readers |
| `music` | Music annotation scores (beat, chord, key and section measures from mir_eval) in the `music_eval` export |
| `vision` | The server-side SAM endpoints, and HEIC and RAW images |
| `decision` | Running the Laya decision model in the server process |
| `embeddings` | `sentence-transformers`, for embedding vectorizers, diversity ordering and the `setfit` trainer |
| `train-text`, `train-vision`, `train-audio`, `train-llm` | The [model trainers](../ai-intelligence/model_training.md#trainers) for text, images, audio and LLMs |
| `train` | All four `train-*` extras |
| `all` | `ai`, `formats`, `text-image`, `viz`, `export`, `huggingface`, `auth`, `langchain`, `db`, `mysql`, `deploy`, `hosting`, `preview`, `mcp`, `transcribe` and `otel` |

`vision`, `decision`, `embeddings` and the `train-*` extras install PyTorch,
which is several gigabytes, so `all` leaves them out. It also leaves out
`fiftyone`, `saml` and the science extras.

Or skip Python entirely and use the published image, which has everything
installed:

```bash
docker run -p 8000:7860 -v "$PWD/myproject:/app" ghcr.io/davidjurgens/potato:latest
```

Then follow the [Quick Start](../quick-start.md) to build a task, and start it
with:

```bash
potato start myproject/config.yaml -p 8000
```

The task is at <http://localhost:8000>. Nobody else can reach it. To let other
people in for a short session, run `potato share myproject/config.yaml`, which
gives you a public HTTPS link until you press Ctrl-C. For anything longer, put
the task in the cloud.

## In the cloud

### With one command

`potato deploy` takes the config you already have and does the rest: it
creates the server, gets an HTTPS certificate, uploads the project, starts the
task, and gives you a URL.

```bash
pip install 'potato-annotation[deploy]'          # most targets
pip install 'potato-annotation[deploy-aws]'      # AWS
pip install 'potato-annotation[deploy-openstack]' # Jetstream2 and other OpenStack clouds

potato deploy up myproject/config.yaml --provider aws --dry-run   # see the plan and the cost
potato deploy up myproject/config.yaml --provider aws             # do it
```

`--dry-run` needs no account. It prints every resource that would be created,
the cost per month, and anything in your config that is risky on a public
server. Before any provider creates anything, it shows you the same plan and
waits for you to confirm.

When the study is finished:

```bash
potato deploy pull myproject/config.yaml      # download the annotations
potato deploy destroy myproject/config.yaml   # stop paying
```

[Deploying a task](one-command-deploy.md) covers the whole lifecycle.

### With a button

A deploy button sets up a copy of your task from its git repository in one
click. Use one when other people should be able to run the task in their own
accounts. [Deploy buttons](deploy-buttons.md) explains how to generate the files
for Heroku, Render, AWS and Railway.

### On a server you already have

Run the [Docker image](docker.md) behind any HTTPS reverse proxy. Use one
worker process: Potato keeps its state in memory, and two processes would each
hand out the same items. [Reverse proxy](reverse-proxy.md) has nginx and Caddy
examples.

## Targets that are not supported

These platforms were considered and left out on purpose:

| Platform | Why not |
|---|---|
| Google Cloud Run | Its storage options (Cloud Storage FUSE, NFS) cannot hold a SQLite database safely, and keeping one instance running costs about $50/month. |
| Azure Container Apps | Its persistent storage is Azure Files over SMB, where SQLite is known to report "database is locked". If you have Azure student credit, use an Azure VM with [Docker](docker.md). |
| AWS App Runner | Closed to new customers since 30 April 2026. |
| Lightsail container services | No persistent storage. |
| Koyeb | The plan with persistent storage starts at $29/month, and the platform has changed direction since it was acquired in 2026. |
| Porter | Runs Kubernetes in your own cloud account; the minimum cost is about $225/month. |
| Oracle Cloud Always Free | Its Arm VMs work with [Docker](docker.md), but Oracle reclaims instances it considers idle, and an annotation server between sessions looks idle. |
| Coolify, Dokploy, CapRover | These add a platform layer on top of a VM. For a single container, `--provider hetzner` gets you the same VM without it. |

## Related

- [Quick Start](../quick-start.md): build your first task
- [Deploying a task](one-command-deploy.md): the `potato deploy` lifecycle
- [Backups](deploy-backups.md): keeping data safe on hosts whose disk does not last
- [Getting annotations back](deploy-pull.md)
