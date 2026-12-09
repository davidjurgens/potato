# Configuration Guide

Every part of a Potato task lives in one YAML file: server settings, data paths, annotation schemes, users, assignment, and the optional features. This page walks through each section.

> **Looking for a quick lookup?** See the [Configuration Reference](config_reference.md) for a complete table of all config keys, annotation types, and their required fields.

## Table of Contents

1. [Config File Structure and Validation](#config-file-structure-and-validation)
2. [Basic Configuration](#basic-configuration)
3. [Server Configuration](#server-configuration)
4. [Data Configuration](#data-configuration)
5. [Instance Display](#instance-display)
6. [Annotation Schemes](#annotation-schemes)
7. [User Management](#user-management)
8. [Assignment Strategies](#assignment-strategies)
9. [UI and Layout Configuration](#ui-and-layout-configuration)
10. [AI Support](#ai-support)
11. [Advanced Features](#advanced-features)
12. [Complete Example](#complete-example)

## Config File Structure and Validation

### Config File Location Requirements

**Important**: Your YAML configuration file must be located within the `task_dir` specified in the configuration. This is a security requirement that ensures all project files are properly contained.

#### Valid Config File Structure

```
my_annotation_project/
├── config.yaml                    # the config file, inside task_dir
├── data/
│   └── my_data.json
├── output/
│   └── annotations/
└── templates/
    └── custom_layout.html
```

With this structure, your `config.yaml` would contain:
```yaml
task_dir: my_annotation_project/
data_files:
  - data/my_data.json
output_annotation_dir: output/annotations/
# ... other configuration
```

#### Alternative Structure: Using task_dir='.' (Recommended for Portability)

Using `task_dir: .` makes your configuration portable because paths are resolved relative to the config file's location.

```
my_annotation_project/
├── config.yaml                    # the config file, with task_dir: .
├── data/
│   └── my_data.json
└── output/
    └── annotations/
```

```yaml
task_dir: .                        # Resolves to my_annotation_project/
data_files:
  - data/my_data.json
output_annotation_dir: output/annotations/
# ... other configuration
```

#### Alternative Structure with Configs Subdirectory

```
my_annotation_project/
├── configs/
│   ├── config1.yaml              # config files, in a configs/ subdirectory
│   └── config2.yaml
├── data/
│   └── my_data.json
└── output/
    └── annotations/
```

With this structure, your config files would contain:
```yaml
task_dir: ..                       # Resolves to my_annotation_project/ (parent of configs/)
data_files:
  - data/my_data.json
output_annotation_dir: output/annotations/
# ... other configuration
```

**Note**: `task_dir` is resolved relative to the config file's directory, so `..` from `configs/` becomes `my_annotation_project/`.

### Starting the Server

#### Option 1: Direct Config File (Recommended)
```bash
# Start with a specific config file
python potato/flask_server.py start my_annotation_project/config.yaml -p 8000
```

#### Option 2: Project Directory (Multiple Configs)
```bash
# Start with a project directory (will prompt to choose config if multiple exist)
python potato/flask_server.py start my_annotation_project/ -p 8000
```

### Path Resolution Rules

#### Task Directory Resolution

**Important**: The `task_dir` setting is resolved relative to the config file's directory, not the current working directory. This makes configurations portable.

| `task_dir` Value | Config File Location | Resolved `task_dir` |
|------------------|---------------------|---------------------|
| `.` | `/project/configs/config.yaml` | `/project/configs/` |
| `..` | `/project/configs/config.yaml` | `/project/` |
| `../output` | `/project/configs/config.yaml` | `/project/output/` |
| `/absolute/path` | (anywhere) | `/absolute/path` (unchanged) |

#### Other Paths

All other relative paths in your configuration are resolved relative to the `task_dir`:

- **Data files**: `data/my_data.json` → `{task_dir}/data/my_data.json`
- **Output directory**: `output/annotations/` → `{task_dir}/output/annotations/`
- **Site directory**: `templates/` → `{task_dir}/templates/`
- **Custom datasets**: `custom_data/` → `{task_dir}/custom_data/`

### Special Path Values

Some configuration fields accept special values instead of file paths:

- `"null"` - Disable the feature
- `"default"` - Use the default implementation
- `null` (YAML null) - Disable the feature

Example:
```yaml
site_dir: default          # Use default templates
```

### Validation Requirements

Potato validates your configuration to ensure:

1. **Config file location**: The config file must be within the specified `task_dir`
2. **Required fields**: All mandatory configuration fields are present
3. **File existence**: All referenced data files exist and are accessible
4. **Path security**: All paths are secure and don't escape the project directory
5. **Schema validation**: Annotation schemes have valid configurations

### Common Validation Errors

- **"Configuration file must be in the task_dir"**: Your config file is outside the `task_dir` specified in the YAML
- **"Data file not found"**: A referenced data file doesn't exist at the specified path
- **"Missing required configuration fields"**: Required fields like `task_dir`, `data_files`, etc. are missing
- **"Path resolves outside project directory"**: A file path would escape the project directory (security violation)

## Basic Configuration

### Core Settings

```yaml
# Task name, shown to annotators and in the browser title
annotation_task_name: Sentiment Analysis Task

# Root directory for your task's design and output
task_dir: my_task/

# Port for the server to run on
port: 8000
```

**Key Options:**
- **`annotation_task_name`**: Name of the annotation task, shown in the page header and the browser title
- **`port`**: Port number for the server (default: 8000)
- **`task_dir`**: The root directory for the task. All custom layout, data, and annotations will be placed in this directory. When set to `.` or a relative path, it is resolved relative to the config file's directory (not the current working directory). Using `task_dir: .` is recommended for portable configurations.

## Server Configuration

### Basic Server Settings

```yaml
server:
  port: 8000
  host: "0.0.0.0"  # Listen on all interfaces

# Top-level keys, not part of the server block
require_password: true
persist_sessions: false
```

The `server` block takes only `port`, `host` and `debug`. `require_password`
and `persist_sessions` are top-level keys; nested under `server` they are
ignored.

### Advanced Server Settings

```yaml
site_dir: default  # or path to custom template directory
alert_time_each_instance: 10  # Seconds before alert (very high = disabled)
debug: false  # Debug mode. Requests from this machine also skip admin authentication
```

### Session cookie

```yaml
session_cookie_samesite: Lax   # Lax, Strict or None
session_cookie_secure: true    # unset: Secure whenever the request came over HTTPS
```

The session cookie is `SameSite=Lax` by default, so the browser does not send
it with a form posted from another site. Crowd deployments (`crowdsourcing.provider`
or `login.type: url_direct`/`prolific`) keep the browser's default instead,
because the platform shows the task inside its own page and a Lax cookie is not
sent from inside another site's frame. If the task runs in a frame and sessions
are lost, set `session_cookie_samesite: None` with `session_cookie_secure: true`
and serve over HTTPS.

Left unset, `session_cookie_secure` marks the cookie Secure on every response
to a request that arrived over HTTPS, directly or through a proxy that
`POTATO_PROXY_FIX` trusts. Set it to `false` only to turn that off.

Whatever the cookie settings, the server answers 403 to a POST, PUT, PATCH or DELETE
that carries the session cookie and names another site in `Origin` or
`Referer`. Requests that authenticate with `X-API-Key`, `Authorization` or
`X-Agent-Token` are not checked, since a page on another site cannot set those
headers. Behind a reverse proxy, only the host names are compared, so a proxy
that terminates TLS without `POTATO_PROXY_FIX` still works.

Logging out, or changing a password, ends every session the user has, not only
the one in the browser that asked. A copy of the cookie taken earlier stops
working. A `/logout` link followed from another site shows a "Log out?" page
with a button instead of logging out at once; the study's own logout links
are unaffected.

### Media access

```yaml
media_access: per_item     # or signed_in
```

Files under the media directory are never served to a visitor who is not
signed in. With `per_item` (the default), a file whose name appears in an
item's data is served only to people who have one of those items: in their
queue, as their current training item, or in a live session or room they are
in. Admins, adjudicators and anyone with export rights get every file. A file
that no item names, or that the config or a training item names (instruction
images, consent logos), goes to anyone signed in. A file inside a folder that
an item names (a DICOM series, say) counts as named by that item. Paths are
compared after resolving them to the real file on disk, so `dirA/scan.png`
and `dirB/scan.png` are different files, and `/media/scan.png/.` is the same
file as `/media/scan.png`. Item data may name a file as a bare path
(`scans/a.png`), as `/media/scans/a.png`, as a full URL to the server, in an
HTML attribute (`src`, `href`, every entry of a `srcset`), in a Markdown image
or a CSS `url()`, URL-encoded or HTML-escaped or not. A file that no
reference resolves to but whose name appears in an item's text goes to that
item's holders too. New items are matched from the next request on; a reference added by editing an existing item is picked up within
five minutes.

Files and folders whose names start with a dot are never served from the
media directory, whatever `media_access` says, so a `media_directory: .`
does not hand out `.potato/` or `.git/`.

`signed_in` drops the per-item check and serves any file to any signed-in
account. Use it only if a feature of yours shows people items outside their
queue and their media stops loading with a 403.

### Request limits

```yaml
max_request_mb: 64             # largest request body, in MB
ai_requests_per_minute: 120    # AI calls one user's page may make; 0 = no limit
```

`max_request_mb` caps every request body. The experiment runtime routes, which
take a whole run's data, have their own larger ceiling.

`ai_requests_per_minute` limits the AI hints, option highlights, critique,
chat, prelabels and Boundary Lab probes that one signed-in user can trigger,
plus waveform generation and think-aloud transcription. Over the limit the
server answers 429 with `Retry-After`. `ai_budget.cap_usd` applies only to
admin batch runs, so this is the limit on annotator-triggered spend.

After 10 failed sign-ins for one username, or 50 from one address, within 15
minutes, further attempts get a 429 until the oldest failure is 15 minutes old.
Wrong admin keys on `/admin` are counted the same way.

A save to `/updateinstance` is refused with 400, and nothing in it is stored,
when a schema name in it starts with `=`, `+`, `-` or `@` (or a full-width
look-alike), starts or ends with a space, contains a control character or any
separator other than a plain space, or is longer than 128 characters. The name becomes a column in the
CSV export, where a leading `=` would run as a spreadsheet formula. Text
cells and column headers in the CSV and TSV exports get the same protection: a cell that starts
with one of those characters is written with a leading apostrophe, which the
spreadsheet hides. Numbers such as `-5` are left alone.

### Admin Dashboard Authentication

The admin dashboard at `/admin` requires an API key for access. Configure it using one of these methods:

```yaml
# Option 1: Set in config file
admin_api_key: your_secret_key_here
```

```bash
# Option 2: Set via environment variable
export POTATO_ADMIN_API_KEY=your_secret_key_here
```

If no key is configured, Potato automatically generates a secure random key and saves it to `admin_api_key.txt` in your task directory. The key persists across server restarts.

| Setting | Description |
|---------|-------------|
| `admin_api_key` | API key for admin dashboard access. If not set, auto-generated. |
| `debug` | When `true`, admin endpoints are accessible without authentication. |

## Data Configuration

### Input Data

```yaml
data_files:
  - data/my_data.json                      # simple string path (utf-8)
  - path: data/another_dataset.csv         # dict form (utf-8 default)
  - path: data/latin1_data.json            # dict form with explicit encoding
    encoding: latin-1

item_properties:
  id_key: id           # Field name for item ID
  text_key: text       # Field name for item text
  kwargs:              # Optional: additional fields to pass to templates
    - metadata
    - source
  private_keys:        # Optional: fields the annotator's browser never receives
    - model_a
    - model_b
```

`private_keys` lists item fields to leave out of everything sent to the
annotator's browser: the page's item data, `/api/instance_data` and
`/api/current_instance`. They stay in the data file and in exports. Use it to
keep a comparison blind, for example the model behind each response in a
`pairwise` task. The `id_key` and `text_key` fields cannot be private.

The `encoding` field (optional, default `utf-8`) can be set per-file using the dict form. Any [Python-recognized encoding](https://docs.python.org/3/library/codecs.html#standard-encodings) is accepted.

For directory watching, set `data_directory_encoding` to apply a single encoding to all files in the watched directory:

```yaml
data_directory: ./data/incoming
data_directory_encoding: shift_jis
```

### Output Configuration

```yaml
output_annotation_dir: your_task_dir/annotations/
annotation_codebook_url: https://docs.google.com/document/d/...

# Auto-export: automatically export annotations in additional formats
# during annotation. Accepts a single format or a list.
# Supported: csv, tsv, jsonl, parquet, coco, yolo, conll_2003, etc.
export_annotation_format: "csv"              # single format
export_annotation_format: ["csv", "jsonl"]   # multiple formats
auto_export_interval: 60                     # seconds between exports (default: 60)
```

Annotations are always saved as per-user `user_state.json` files in `output_annotation_dir`. The `export_annotation_format` setting additionally auto-exports to the specified format(s) into an `exports/` subdirectory. You can also export manually at any time using the export CLI — see [Export Formats](../data-export/export_formats.md).

> **Note:** `output_annotation_format` is deprecated. The loader reads it as `export_annotation_format` and logs a warning, turning `json` into `jsonl` because no exporter is called `json`. It will stop being read in a later release. `potato migrate <config> --to-v2` renames it for you.

## Instance Display

Instance display separates **what content to show annotators** from **what annotations to collect**. This allows you to display any combination of content types (images, videos, audio, text) alongside any annotation schemes.

### Basic Configuration

```yaml
instance_display:
  fields:
    - key: "image_url"           # Field name in your data JSON
      type: "image"              # Content type
      label: "Image to classify" # Optional header
      display_options:
        max_width: 600
        zoomable: true

  layout:
    direction: "vertical"        # vertical or horizontal
    gap: "20px"
```

### Supported Display Types

| Type | Description |
|------|-------------|
| `text` | Plain text content |
| `html` | Sanitized HTML content |
| `image` | Image display with zoom |
| `volume` | 3D medical volume (DICOM, NIfTI, MGZ) in three linked views, read-only; can overlay a label map ([guide](../annotation-types/multimedia/volume_annotation.md#a-volume-to-look-at-the-volume-display)) |
| `video` | Video player |
| `audio` | Audio player |
| `dialogue` | Conversation turns |
| `pairwise` | Side-by-side comparison |

### Example: Image Classification

To show an image and collect a radio answer about it, declare the image under `instance_display` and the question under `annotation_schemes`. The `image_annotation` schema is for drawing on the image, not for displaying it.

```yaml
# Display the image; collect the label separately
instance_display:
  fields:
    - key: image_url
      type: image

annotation_schemes:
  - annotation_type: radio
    name: category
    labels: [A, B, C]
```

For all display options, span annotation support, and multi-modal examples, see [Instance Display Configuration](../annotation-types/instance_display.md).

## Annotation Schemes

Potato supports multiple annotation types. Each scheme defines one annotation question or task.

### Radio Button (Single Choice)

```yaml
annotation_schemes:
  - annotation_type: radio
    name: sentiment
    description: What is the sentiment of this text?
    labels:
      - positive
      - negative
      - neutral
    sequential_key_binding: true  # Enable keyboard shortcuts (1, 2, 3)
    horizontal: false             # Display horizontally
    has_free_response:
      instruction: Please specify other sentiment:
```

### Multiselect (Multiple Choice)

```yaml
annotation_schemes:
  - annotation_type: multiselect
    name: topics
    description: What topics are mentioned? (Select all that apply)
    labels:
      - politics
      - technology
      - sports
      - entertainment
    sequential_key_binding: true
    has_free_response:
      instruction: Other topics:
```

### Likert Scale

```yaml
annotation_schemes:
  - annotation_type: likert
    name: quality
    description: How would you rate the quality of this text?
    min_label: Very Poor
    max_label: Excellent
    size: 5  # Number of scale points
    sequential_key_binding: true
```

### Text Input

```yaml
annotation_schemes:
  - annotation_type: text
    name: summary
    description: Please provide a brief summary:
    multiline: true
    rows: 4
    cols: 60
    allow_paste: true  # Allow pasting (default: true)
```

### Slider

```yaml
annotation_schemes:
  - annotation_type: slider
    name: confidence
    description: How confident are you in your assessment?
    min_value: 0
    max_value: 10
    starting_value: 5
    step: 1
```

### Number Input

```yaml
annotation_schemes:
  - annotation_type: number
    name: word_count
    description: How many words are in this text?
    min: 0
    max: 1000
    step: 1
```

### Select Dropdown

```yaml
annotation_schemes:
  - annotation_type: select
    name: category
    description: Select the most appropriate category:
    labels:
      - News
      - Opinion
      - Review
      - Tutorial
      - Story
```

### Span Annotation (Text Highlighting)

```yaml
annotation_schemes:
  - annotation_type: span
    name: sentiment_spans
    description: Highlight text spans with different sentiments
    labels:  # color is optional on each label
      - name: positive
        color: "#4CAF50"
      - name: negative
        color: "#f44336"
      - name: neutral
        color: "#9E9E9E"
    bad_text_label:  # Optional: checkbox for invalid text
      label_content: No answer
```

### Multirate (Matrix Rating)

```yaml
annotation_schemes:
  - annotation_type: multirate
    name: quality_ratings
    description: Rate the following aspects:
    display_config:
      num_columns: 1
    options:
      - Clarity
      - Accuracy
      - Relevance
    labels:
      - Strongly Disagree
      - Disagree
      - Neutral
      - Agree
      - Strongly Agree
    label_requirement:
      required: true
    option_randomization: false
    sequential_key_binding: true
```

### Video/GIF Labels

```yaml
annotation_schemes:
  - annotation_type: multiselect
    name: gif_reply
    video_as_label: true
    description: Select appropriate GIF replies
    labels:
      - name: "{{instance_obj.gifs[0]}}"
        videopath: /files/{{instance_obj.gifs_path[0]}}
      - name: "{{instance_obj.gifs[1]}}"
        videopath: /files/{{instance_obj.gifs_path[1]}}
```

## User Management

### Basic User Configuration

```yaml
user_config:
  allow_all_users: true  # Allow any user to register
  users: []             # Pre-defined users (empty = none)
```

### Authentication Configuration

```yaml
# Require password for login (default: true)
require_password: true

authentication:
  # Backend: "in_memory" (default), "database", "clerk", or "oauth"
  method: in_memory

  # Path to persistent user credential file (in_memory method only)
  # When set, user registrations and password changes persist to this file
  # Mutually exclusive with method: database
  user_config_path: user_credentials.jsonl

  # Database connection URL (database method only)
  # Alternatively set POTATO_DB_CONNECTION environment variable
  # database_url: "sqlite:///data/auth.db"
```

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `require_password` | boolean | `true` | Require password for login |
| `authentication.method` | string | `"in_memory"` | Backend: `in_memory`, `database`, `clerk`, `oauth` |
| `authentication.user_config_path` | string | auto-generated | Path to JSONL file for user persistence |
| `authentication.database_url` | string | `sqlite:///potato_users.db` | Database URL (for `database` method) |

See [Password Management](../auth-users/password_management.md) for password security, reset flows, and database backend details.
See [SSO & OAuth Authentication](../auth-users/sso_authentication.md) for Google, GitHub, and institutional SSO.

### Advanced User Settings

```yaml
max_annotations_per_user: 10  # Maximum annotations per user

login:
  type: url_direct           # Login type
  url_argument: PROLIFIC_PID # URL parameter for user ID

jumping_to_id_disabled: true   # Disable go-to instance feature
hide_navbar: true              # Hide navigation bar

allow_phase_back_navigation: true  # Allow backward navigation across phases (default: false)
```

When `allow_phase_back_navigation` is disabled (the default), the Back button is automatically hidden on the first page of the workflow and on the first annotation instance, since there is no valid previous destination. When enabled, the Back button is always shown and users can return to previous phases.

## Database Configuration

### MySQL Database Setup

Potato can store annotations in MySQL instead of files. It needs the MySQL
driver, which is not installed by default:

```bash
pip install 'potato-annotation[mysql]'
```

If the driver is missing or the database cannot be reached, `potato start`
stops with an error. It does not fall back to files, so annotations never end up
somewhere other than the database you configured. To use it:

```yaml
database:
  type: mysql
  host: localhost
  port: 3306
  database: potato_annotations
  username: potato_user
  password: ${POTATO_DB_PASSWORD}  # Use environment variable for security
  charset: utf8mb4
  pool_size: 10
```

### Database Configuration Options

- **`type`**: `mysql`. Leave the block out to store state in files.
- **`host`**: Database server hostname
- **`port`**: Database server port (default: 3306)
- **`database`**: Database name
- **`username`**: Database username
- **`password`**: Database password (use environment variables for security)
- **`charset`**: Character encoding (default: utf8mb4)
- **`pool_size`**: Connection pool size (default: 10)

### Where annotator state goes

Each annotator's state is stored as one JSON document in the
`user_state_documents` table. It is the same document the file backend writes
to `annotation_output/<user>/user_state.json`, so every kind of answer is kept,
including spans, links, events, training progress and survey answers. The
annotation history goes in `annotation_history_log`, one row per action. Potato
creates both tables on first start and loads every stored annotator at boot.

The data items themselves, exports and the rest of the output directory are
still files. Only annotator state moves to the database.

The admin and MCP exports, the export CLI (`python -m potato.export`), paper mode, auto-export
(`export_annotation_format`) and model training read annotator state from the
database. When the export CLI runs on another machine, it connects with the
config's `database` block, so that machine needs the driver and network access
to the database. `${VAR}` references in `password` are expanded as they are at
startup.

The other tools that handle saved state work with the database too:

- `potato repair-annotations` reads each state from the database and writes
  the repair back. With a backup, the old document goes to
  `annotation_output/<user>/user_state.json.bak`.
- The admin data archive, and so `potato deploy pull`, writes each annotator
  out of the database as `annotation_output/<user>/user_state.json` and
  `annotation_history.jsonl`, the layout the file backend uses. A pull from a
  VM or a local container goes through that archive rather than SSH or
  `docker cp`, so it needs the deployment's URL and admin key.
- The `backup` and `huggingface_backup` mirrors write the same files under
  `_databases/mysql/` on each cycle. Restore on boot runs only when the
  database is empty, and the restored annotators are imported into it.
- `filter_by_prior_annotation` reads an earlier task in MySQL when the filter
  carries that task's `database` block.

At startup Potato imports every `annotation_output/<user>/user_state.json`
whose user is not in the database yet, with its history. That covers a file
study switched to MySQL and a project made by `potato import --seed-user`. When
both exist, the database copy wins, and the files are left where they are.

The backup mirrors are not a substitute for backing up the database itself
with your usual MySQL tooling, such as `mysqldump`.

Older releases defined tables named `user_states`, `label_annotations` and so
on. They could not be created on MySQL 8 with utf8mb4, so no database holds data
in them and there is nothing to migrate. Potato no longer creates them.

### Environment Variables

For security, use environment variables for database credentials:

```bash
export POTATO_DB_PASSWORD="your_secure_password"
```

Then reference it in your config:

```yaml
database:
  password: ${POTATO_DB_PASSWORD}
```

### Database Setup

1. **Create Database**:
   ```sql
   CREATE DATABASE potato_annotations CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
   ```

2. **Create User**:
   ```sql
   CREATE USER 'potato_user'@'localhost' IDENTIFIED BY 'your_password';
   GRANT ALL PRIVILEGES ON potato_annotations.* TO 'potato_user'@'localhost';
   FLUSH PRIVILEGES;
   ```

3. **Tables**: Potato will automatically create the required tables on first startup.

### Migration from File-Based Storage

To migrate existing annotations from file-based to database storage:

1. Backup your existing annotation data
2. Configure the database connection
3. Start Potato with the new configuration
4. Existing data will be loaded from files and stored in the database

### Performance Considerations

- **Connection Pooling**: Adjust `pool_size` based on expected concurrent users
- **Indexing**: Database tables include appropriate indexes for common queries
- **Backup**: Regular database backups are recommended for production use

## Assignment Strategies

Potato supports multiple strategies for assigning items to annotators.

### Strategy Configuration

```yaml
assignment_strategy: random  # Options: random, fixed_order, least_annotated, max_diversity
max_annotations_per_item: 3  # -1 for unlimited
random_seed: 1234            # seed for random assignment (default 1234)
```

These are top-level keys. Potato does not read a nested `assignment:` block.

### Available Strategies

All thirteen values of `assignment_strategy`, as defined by `AssignmentStrategy`
in `potato/item_state_management.py`:

| Strategy | What it does |
|----------|--------------|
| `random` | Assigns items randomly to annotators |
| `fixed_order` | Assigns items in the order they appear in the dataset |
| `least_annotated` | Prioritizes items with the fewest annotations |
| `max_diversity` | Prioritizes items with the highest disagreement in existing annotations |
| `active_learning` | Serves the item pool in its current order. With [`active_learning.enabled`](../ai-intelligence/active_learning_guide.md) set, the manager reorders that pool by query strategy after each retrain, so the most informative unlabeled items come first. Without it, the order is whatever you configured |
| `category_based` | Assigns items matching the annotator's qualified [categories](../advanced/category_assignment.md) |
| `diversity_clustering` | Samples items round-robin from embedding clusters ([diversity ordering](../workflow/diversity_ordering.md)) |
| `batch` | Restricts assignment to configured annotator/item cohorts ([batch assignment](../advanced/task_assignment.md)) |
| `priority` | Serves items by a triage signal, errors and low scores first ([triage queue](../agent-evaluation/triage_queue.md)) |
| `psychometric` | Routes items by expected information gain under a live IRT model, so confident items stop consuming annotation budget ([psychometrics](../advanced/psychometrics.md)) |
| `llm_confidence` | Least-confident prelabel first, then prelabels with no confidence, then items with no prelabel in configured order |
| `model_review` | Serves prelabelled items least-confident first, for review of model output ([model review](../ai-intelligence/model_review.md)) |
| `engine` | Serves the labeling engine's requests (calibration, verification, audit, adjudication) in its priority order ([labeling engine](../labeling-engine/overview.md)) |

The 1.x `automatic_assignment` block is not read; [Task
Assignment](../advanced/task_assignment.md#moving-from-automatic_assignment)
maps its keys onto these.

## UI and Layout Configuration

### Layout Configuration

```yaml
# Custom layout for the annotation page (does NOT apply to phase pages)
task_layout: "templates/my_layout.html"

# Per-phase layout overrides (optional)
phases:
  consent:
    type: consent
    file: surveyflow/consent.json
    task_layout: "templates/consent_layout.html"  # only for this phase
```

> **Note:** `html_layout`, `surveyflow_html_layout`, and `use_dedicated_layout` are legacy keys that have no effect in the current version. Use `task_layout` for the annotation page and per-phase `task_layout` overrides for phase pages.

### UI Customization

```yaml
ui:
  theme: auto                 # auto, light or dark
  max_instance_height: 400    # cap the instance text height, in pixels
```

### Keyboard Shortcuts

```yaml
horizontal_key_bindings: true

annotation_schemes:
  - annotation_type: radio
    name: sentiment
    labels: [positive, negative, neutral]
    sequential_key_binding: true   # per scheme: keys 1, 2, 3
```

`sequential_key_binding` belongs on an annotation scheme, not at the top level.

When several schemes on a page use `sequential_key_binding`, each gets its own
keys: the first takes the number row, the next the row below it, and so on.
Keys that another scheme already binds are skipped. Those include any label's
`key_value` and the fixed keys of pairwise (`1`, `2`, and `0` for a tie), BWS
(the number row for best, `q w e r …` for worst) and triage (`1`, `2`, `3`, or
its `accept_key`, `reject_key` and `skip_key`). When two schemes fix the same
key, as two binary pairwise schemes do, neither can be moved, so Potato logs a
warning naming both. A press of that key reaches only one of them, or all of
them at once.

Viewer keys are skipped too. Image, video, audio, point-cloud, rollout and
interval annotation listen for their own keys across the whole page, so a
label shortcut on one of those keys either does nothing or fires along with the
viewer's action. In image annotation, for example, `r` picks the bounding-box
tool and `0` fits the image. Audio also uses `1`–`9` to pick its first nine
labels, and interval annotation uses the keys it fills in for its labels. A label
whose `key_value` is a viewer key gets the same warning. Spectrogram, volume
and microscopy annotation and the listening and triad tests are not affected:
they take keys only while focus is inside them.

The left and right arrow keys move to the previous and next item, except where
something on the page uses them: a text field, a drop-down list, a slider, a
video or audio player, and a radio button or tab reached with Tab, where they
move the choice. After a click on a radio button's label, they change the item.

The first Tab on an annotation page focuses a "Skip to task" link. Enter on it
moves focus past the navigation bar to the task. Once an annotator closes the
instructions banner (`annotation_instructions`), it stays closed on later items
until they close the browser tab or the instructions change.

## AI Support

With `ai_support` on, an LLM suggests labels and highlights keywords in the text while the annotator works. The annotator still makes the call.

### Basic AI Configuration

```yaml
ai_support:
  enabled: true
  endpoint_type: "openai"  # or "anthropic", "huggingface", "ollama", "gemini", "vllm"
  ai_config:
    model: "gpt-4o-mini"
    api_key: "your-api-key-here"
    temperature: 0.7
    max_tokens: 100
```

### Supported Providers

- **Cloud-based**: OpenAI, Anthropic, Google Gemini, Hugging Face
- **Local**: Ollama, VLLM

For detailed setup instructions and configuration options, see [AI Support Documentation](../ai-intelligence/ai_support.md).

## Advanced Features

### Survey Pages and Screening

Consent, screening and post-study survey pages are phases:

```yaml
phases:
  order: [consent, prestudy, annotation, poststudy]
  consent:
    type: consent
    file: surveys/consent.json
  prestudy:
    type: prestudy
    file: surveys/screener.json
  poststudy:
    type: poststudy
    file: surveys/demographics.json
```

[Survey Flow](../workflow/surveyflow.md) covers the question files, and
[Experiment Flow](../workflow/experiment_flow.md) covers `exit_when` for
screening people out. The 1.x `surveyflow` and top-level `prestudy` blocks are
not read, and Potato names them at boot if a config still sets them. To grade
a qualification against known answers, use the
[training phase](../workflow/training_phase.md).

### Active Learning

Active learning reorders the queue so the instances a model is least sure about come first. The [Active Learning Guide](../ai-intelligence/active_learning_guide.md) covers every option.

```yaml
active_learning:
  enabled: true
  schema_names: ["sentiment", "topic"]
  min_annotations_per_instance: 2
  min_instances_for_training: 20
  update_frequency: 10
  max_instances_to_reorder: 100
  classifier_name: "sklearn.linear_model.LogisticRegression"
  vectorizer_name: "sklearn.feature_extraction.text.TfidfVectorizer"
  vectorizer_kwargs:
    max_features: 1000
    stop_words: "english"
  resolution_strategy: "majority_vote"
  random_sample_percent: 20

  # Optional: LLM integration
  llm_enabled: false
  llm_config:
    endpoint_url: "http://localhost:8000"
    model_name: "llama-2-7b"
    use_mock: true

  # Optional: Model persistence
  model_persistence_enabled: false
  model_save_directory: "./models"
  model_retention_count: 2
```

### List as Text Configuration

```yaml
list_as_text:
  text_list_prefix_type: alphabet  # Options: alphabet, number, none
  horizontal: true
```

### Keyword Highlights

Admin-defined keywords that are automatically highlighted in the text to help annotators identify relevant content.

```yaml
# Path to TSV file with keywords (relative to task_dir)
keyword_highlights_file: data/keywords.tsv

# Configure colors for keyword labels (optional)
ui:
  spans:
    span_colors:
      sentiment:
        positive: "(34, 197, 94)"    # Green
        negative: "(239, 68, 68)"    # Red
```

The TSV file format:
```
Word	Label	Schema
love	positive	sentiment
excel*	positive	sentiment
terrible	negative	sentiment
```

Features:
- **Wildcard support**: Use `*` for prefix/suffix matching (e.g., `excel*` matches "excellent")
- **Case-insensitive**: Matching ignores case
- **Word boundaries**: Non-wildcard terms match whole words only
- **Multiple schemas**: One file can define keywords for multiple annotation schemas

#### Randomization Settings

For research purposes, you can configure keyword highlight randomization:

```yaml
keyword_highlight_settings:
  keyword_probability: 1.0       # Probability of showing each matched keyword (0.0-1.0)
  random_word_probability: 0.05  # Probability of highlighting random words as distractors
  random_word_label: "distractor" # Label for random word highlights
  random_word_schema: "keyword"   # Schema for random word highlights
```

| Setting | Default | Description |
|---------|---------|-------------|
| `keyword_probability` | 1.0 | Probability (0.0-1.0) that each matched keyword is shown |
| `random_word_probability` | 0.05 | Probability of highlighting random words as distractors |
| `random_word_label` | "distractor" | Label for randomly highlighted words |
| `random_word_schema` | "keyword" | Schema for random word highlights |

See [Productivity Features](../administration/productivity.md#admin-keyword-highlights) for detailed documentation.

### Best-Worst Scaling (BWS)

Configure Best-Worst Scaling for efficient ordinal ranking. See [BWS documentation](../annotation-types/comparison/bws.md) for details.

```yaml
bws_config:
  tuple_size: 4
  seed: 42
  scoring:
    method: counting  # Options: counting, bradley_terry, plackett_luce
```

### Iterative BWS

Adaptive Best-Worst Scaling with multiple rounds. See [Iterative BWS](../annotation-types/comparison/iterative_bws.md) for details.

```yaml
ibws_config:
  max_rounds: 5
  scoring_method: counting
```

### MACE (Multi-Annotator Competence Estimation)

Estimate annotator competence using variational Bayes EM. See [MACE documentation](../advanced/mace.md) for details.

```yaml
mace:
  enabled: true
  min_annotations_per_item: 3
  trigger_every_n: 50
```

### Category Assignment

Assign instances to annotators based on expertise categories. See [Category Assignment](../advanced/category_assignment.md) for details.

```yaml
category_assignment:
  enabled: true
  categories:
    - name: "medical"
      qualification_test: "data/medical_test.json"
    - name: "legal"
      qualification_test: "data/legal_test.json"
```

### Diversity Ordering

Present instances in diverse order using embedding-based clustering. See [Diversity Ordering](../workflow/diversity_ordering.md) for details.

```yaml
diversity_ordering:
  enabled: true
  model_name: "all-MiniLM-L6-v2"
  num_clusters: 10
```

### Embedding Visualization

UMAP-based similarity visualization in the admin dashboard. See [Embedding Visualization](../advanced/embedding_visualization.md) for details.

```yaml
embedding_visualization:
  enabled: true
  model_name: "all-MiniLM-L6-v2"
```

### Chat Support

LLM-powered annotator assistance sidebar. See [Chat Support](../ai-intelligence/chat_support.md) for details.

```yaml
chat_support:
  enabled: true
  endpoint_type: "anthropic"
  model: "claude-sonnet-5-5"
  api_key: "${ANTHROPIC_API_KEY}"
```

### Directory Watching

Monitor a directory for new data files. See [Data Directory](data_directory.md) for details.

```yaml
data_directory: "./data/incoming"
watch_data_directory: true
watch_poll_interval: 5.0  # seconds
```

### Partial Loading

Lazy-load large datasets for memory efficiency.

```yaml
partial_loading:
  enabled: true
  batch_size: 100
  cache_size: 500
```

### Format Handling

Configure handlers for non-standard file formats. See [Format Support](../annotation-types/format_support.md) for details.

```yaml
format_handling:
  pdf:
    enabled: true
    renderer: "pdfjs"
  markdown:
    enabled: true
  code:
    enabled: true
    theme: "monokai"
```

### Header Logo

Display a custom logo in the annotation interface header.

```yaml
header_logo: "static/logo.png"
```

## Complete Example

Here's a complete configuration file that demonstrates most features:

```yaml
# Basic Configuration
port: 8000
annotation_task_name: Multi-Modal Text Analysis

data_files:
  - data/my_dataset.json
item_properties:
  id_key: id
  text_key: text
  context_key: context

task_dir: output/comprehensive_task/
export_annotation_format: json
annotation_codebook_url: https://docs.google.com/document/d/...

user_config:
  allow_all_users: true
  users: []
max_annotations_per_user: 20

assignment_strategy: least_annotated
max_annotations_per_item: 3

annotation_schemes:
  - annotation_type: radio
    name: sentiment
    description: What is the overall sentiment of this text?
    labels:
      - positive
      - negative
      - neutral
    sequential_key_binding: true

  - annotation_type: multiselect
    name: topics
    description: What topics are mentioned? (Select all that apply)
    labels:
      - politics
      - technology
      - sports
      - entertainment
      - science
    has_free_response:
      instruction: Other topics:
    sequential_key_binding: true

  - annotation_type: likert
    name: quality
    description: How would you rate the quality of this text?
    min_label: Very Poor
    max_label: Excellent
    size: 5
    sequential_key_binding: true

  - annotation_type: text
    name: summary
    description: Please provide a brief summary of this text:
    multiline: true
    rows: 4
    cols: 60

  - annotation_type: slider
    name: confidence
    description: How confident are you in your assessment?
    min_value: 0
    max_value: 10
    starting_value: 5
    step: 1

  - annotation_type: select
    name: category
    description: Select the most appropriate category:
    labels:
      - News
      - Opinion
      - Review
      - Tutorial
      - Story

  - annotation_type: number
    name: word_count
    description: How many words are in this text?
    min: 0
    max: 10
    step: 1

ui:
  theme: auto

server:
  port: 8000
  host: 0.0.0.0

require_password: true
persist_sessions: false

random_seed: 1234

site_dir: default

alert_time_each_instance: 10000000
```

## Configuration Validation

When you start Potato with a configuration file, it will validate the configuration and report any errors. Common issues include:

- Missing required fields
- Invalid annotation types
- File paths that do not exist
- Invalid assignment strategies
- Malformed YAML syntax

## Practical advice

Get a minimal config running against a handful of items before adding schemes,
because a validation error in a 200-line file is much harder to place than one
in a 20-line file. Scheme names end up in your exported column headers and in
every agreement report, so pick names you will still understand in six months,
and comment anything a reader would otherwise have to reverse-engineer.

Keep configs in version control: they are the record of what annotators
actually saw, and reviewers will ask. Put API keys and database passwords in
environment variables and reference them, so the config stays committable. Back
up the output directory before changing `task_dir`, `output_annotation_dir`, or
any assignment setting mid-study.

## Troubleshooting

### Common Issues
1. **Port Already in Use**: Change the port number in your configuration
2. **File Not Found**: Check that all file paths are correct and files exist
3. **Invalid YAML**: Use a YAML validator to check syntax
4. **Permission Errors**: Ensure Potato has read/write access to directories
5. **Template Errors**: Check that template files exist and are valid HTML
