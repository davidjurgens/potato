# Loading Data from a Directory

Point Potato at a directory and it loads every file in it as annotation instances, optionally watching for new or modified files while the server runs.

## Overview

Instead of specifying individual data files with `data_files`, you can point Potato to a directory containing your data files. All supported files (JSON, JSONL, CSV, TSV) in that directory will be loaded automatically.

This is useful when:
- You have many data files and don't want to list them individually
- You want to dynamically add new files while the server is running
- You're receiving data from an external process that writes to a shared directory

## Configuration

### Basic Usage (Static Loading)

To load all files from a directory at startup:

```yaml
# Load all supported files from this directory
data_directory: "./data/incoming"

# data_files can be empty when using data_directory
data_files: []

# Required: item_properties must still be configured
item_properties:
  id_key: "id"
  text_key: "text"
```

### Live Directory Watching

To automatically detect and load new or modified files while the server is running:

```yaml
data_directory: "./data/incoming"
data_files: []

# Enable live watching (default: false)
watch_data_directory: true

# Optional: how often to check for changes in seconds (default: 5.0)
watch_poll_interval: 10.0

item_properties:
  id_key: "id"
  text_key: "text"
```

## Configuration Options

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `data_directory` | string | - | Path to the directory containing data files |
| `watch_data_directory` | boolean | `false` | Whether to watch for new/modified files |
| `watch_poll_interval` | number | `5.0` | Seconds between directory scans (min: 1.0, max: 3600) |

## Supported File Formats

The directory watcher supports the same formats as `data_files`:

- **JSON** (`.json`) - One JSON object per line, or a JSON array
- **JSONL** (`.jsonl`) - JSON Lines format, one object per line
- **CSV** (`.csv`) - Comma-separated values with header row
- **TSV** (`.tsv`) - Tab-separated values with header row

Each file can contain multiple instances. The `id_key` and `text_key` from `item_properties` determine which fields contain the instance ID and text content.

## Scan order and watch behavior

### At Startup

1. All files with supported extensions in `data_directory` are scanned
2. Each file is parsed according to its extension
3. Instances are added to the annotation queue
4. If `watch_data_directory` is enabled, a background thread starts watching

### During Runtime (when watching is enabled)

1. Every `watch_poll_interval` seconds, the directory is scanned
2. New files are parsed and their instances are added
3. Modified files are re-parsed:
   - New instances are added
   - Existing instances from the same file are updated, unless someone has
     annotated them and the text changed (see Instance Updates)
4. Removed files: instances remain in the system (to preserve any annotations)
5. The search index is rebuilt, so items that arrived after startup are
   findable through `/admin/api/search` and the curation catalog

### Annotators who already finished

An annotator who has annotated everything assigned to them is topped up from
the pool on their next visit, so a standing group of annotators consumes an
incoming stream without anyone creating new accounts. Every assignment cap
still applies: an annotator for whom nothing can be assigned falls through to
the completion page as before.

This includes annotators who have already reached the completion page. If a
new item can be assigned to them, they go back to annotating. They do not see
the post-study pages again: when they finish, they go straight to the
completion page. Because the post-study questions may have changed how they
read the task, the export marks the answers they give after coming back (see
[after the post-study pages](../data-export/export_formats.md#after-the-post-study-pages)).
These annotators stay finished:

- anyone blocked by attention checks or gold accuracy, screened out, or who
  failed training
- anyone the completion page gave a completion code (including the study's
  own `completion_code`), a link or button back to a crowd platform, or credit
  on the platform
- anyone at their limit (`max_annotations_per_user` or `per_annotator_quota`)

With `watch_data_directory` on, annotators have no limit unless you set one.
With `data_files` and nothing arriving live, the default limit is the number
of items loaded when the annotator joined, and it is saved with them. If you
plan to add items there and restart, set `max_annotations_per_user: -1` before
annotators join.

Earlier versions only ran assignment for a user holding *nothing*, so a
returning annotator was retired the first time they drained their queue, and
saw a completion code while unassigned items sat in the pool.

## Example Directory Structure

```
my_project/
├── configs/
│   └── config.yaml
└── data/
    └── incoming/
        ├── batch_001.jsonl
        ├── batch_002.jsonl
        └── new_data.json    # Added while server is running
```

## Example Data Files

### JSONL Format (`batch_001.jsonl`)
```json
{"id": "item_001", "text": "First document to annotate."}
{"id": "item_002", "text": "Second document to annotate."}
{"id": "item_003", "text": "Third document to annotate."}
```

### JSON Format (`batch_002.json`)
```json
[
  {"id": "item_004", "text": "Fourth document."},
  {"id": "item_005", "text": "Fifth document."}
]
```

### CSV Format (`batch_003.csv`)
```csv
id,text,category
item_006,Sixth document to annotate.,news
item_007,Seventh document to annotate.,blog
```

## Combining with data_files

You can use both `data_directory` and `data_files` together. The `data_files` are loaded first, then files from `data_directory`:

```yaml
# Load specific files first
data_files:
  - "data/important_batch.jsonl"

# Then load everything from the directory
data_directory: "./data/incoming"
watch_data_directory: true
```

## Instance Updates

When a file is modified while watching is enabled:

- **New instances** (new IDs) are added to the annotation queue.
- **Existing instances** (same IDs, same file) are updated with the new data.
  If someone has already annotated the item and its text changed, the update
  is refused and an error is logged: span offsets point into the old text, so
  replacing it would move every highlight. Give the edited item a new ID.
- **Removed instances** (IDs no longer in the file) stay in the system, so
  their annotations are kept.

An ID that appears twice keeps its first row. This covers an ID repeated
inside one file and an ID that another file (or `data_files`) already loaded.
The later row is ignored and an error is logged that names both files.
`data_files` refuses to start on the same input; the watcher runs while
annotators are working, so it keeps going instead.

## Error Handling

- Files that fail to parse are logged and skipped (other files still load)
- CSV and TSV cells are read as written, the same way `data_files` reads them
  (see [Data Formats](data_format.md))
- Missing `id_key` in an instance: that instance is skipped with a warning
- Missing `text_key` in an instance: instance loads with a warning
- Directory permissions errors are logged

## Performance Considerations

- **Poll interval**: Higher values reduce CPU usage but delay detection of new files
- **Large directories**: All files are scanned each interval; consider organizing files into subdirectories if you have thousands of files
- **Large files**: Files are fully re-parsed when modified; consider using smaller batch files

## Logging

The directory watcher logs its activity at INFO level:

```
INFO: Loaded 150 instances from data_directory: ./data/incoming
INFO: Directory watching enabled (poll interval: 5.0s)
INFO: Directory scan: 25 instances added, 0 updated
INFO: Directory watcher stopped
```

Enable DEBUG logging to see individual file processing details.
