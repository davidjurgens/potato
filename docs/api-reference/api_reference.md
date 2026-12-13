# Potato API Reference

Potato's HTTP API. Use it to drive Potato from a custom frontend, an automation script, or another system.

---

## Overview

### Base URL
```
http://localhost:8000
```

### Authentication
Most endpoints require an active session. Sessions are established via the login endpoints and maintained via cookies.

A script signs in by posting the login form and keeping the session cookie
(see [Login](#login)), or, where the project enables them, sends a
[personal API token](../auth-users/api_tokens.md) as
`Authorization: Bearer <token>` to act as that token's owner. Admin endpoints
(`/admin/api/*`) also accept the admin API key in an `X-API-Key` header. The
[Python client](python_client.md) wraps all three.

### Response Format
All API endpoints return JSON responses. Error responses include an `error` field with a description.

---

## Session Management

### Login
```http
POST /auth
Content-Type: application/x-www-form-urlencoded
```

**Request Body:**
```
email=your_username&pass=your_password
```

The fields are `email` and `pass`, whatever the login page labels them. The
`email` field holds the username, which need not be an email address. When the
project sets `require_password: false`, `pass` can be left out. The account
must exist: create one first with `POST /register` and the same two fields.

**Response:** Redirects to the annotation page on success. A failed login
re-renders the login page with an error, so check the session afterwards:
`GET /api/current_instance` returns `401` without one.

```python
import requests

session = requests.Session()
session.post("http://localhost:8000/auth",
             data={"email": "alice", "pass": "secret"})
assert session.get("http://localhost:8000/api/current_instance").status_code == 200
```

### Check Session
```http
GET /api/current_instance
```

**Response (authenticated):**
```json
{
  "instance_id": "item_001",
  "current_index": 0,
  "total_instances": 100
}
```

**Response (not authenticated):**
```json
{
  "error": "No active session"
}
```
Status: 401

### Logout
```http
POST /logout
GET /logout
```

**Response:** Redirects to home page. A GET that another site started
(`Sec-Fetch-Site: cross-site`, or a foreign `Referer`) gets a page asking the
user to confirm instead. A POST naming another site in `Origin` or `Referer`
is refused with 403, with or without the session cookie.

---

## Annotation Endpoints

### Get Current Instance
```http
GET /api/current_instance
```

Returns information about the user's current annotation instance.

**Response:**
```json
{
  "instance_id": "item_001",
  "current_index": 5,
  "total_instances": 100
}
```

### Get Instance Content
```http
GET /api/spans/{instance_id}
```

Returns the text content and existing span annotations for an instance.

**Response:**
```json
{
  "instance_id": "item_001",
  "text": "The quick brown fox jumps over the lazy dog.",
  "spans": [
    {
      "id": "span_123",
      "schema": "entities",
      "label": "ANIMAL",
      "title": "ANIMAL",
      "start": 16,
      "end": 19,
      "text": "fox",
      "color": "#ff6b6b"
    }
  ]
}
```

### Get Annotations
```http
GET /get_annotations?instance_id={instance_id}
```

Returns all annotations (labels and spans) for a specific instance.

**Response:**
```json
{
  "label_annotations": {
    "sentiment": ["positive"],
    "rating": ["slider"]
  },
  "label_values": {
    "sentiment": {"positive": "positive"},
    "rating": {"slider": 0}
  },
  "span_annotations": {
    "entities:ANIMAL:16:19": "true"
  }
}
```

`label_annotations` lists the stored label names per schema. `label_values`
gives the value stored under each one, which is the answer itself for text,
number and slider schemas. A value of `0` is an answer and is included; empty
and unticked entries are not.

### Submit Annotation
```http
POST /updateinstance
Content-Type: application/json
```

Submit or update annotations for an instance.

**Request Body (Frontend Format):**
```json
{
  "instance_id": "item_001",
  "annotations": {
    "sentiment:positive": "1",
    "sentiment:negative": "0"
  },
  "span_annotations": [
    {
      "schema": "entities",
      "name": "PERSON",
      "title": "PERSON",
      "start": 0,
      "end": 5,
      "value": "true"
    }
  ],
  "client_timestamp": "2024-01-15T10:30:00Z"
}
```

Each key in `annotations` names a schema and a label in one flat string:
`schema:::label`, or `schema:label`. Both are read. When a key starts with a
configured schema name, that name decides where the label begins, so a schema
called `q1:topic` or a label containing `:::` is read correctly.

An empty string as a value clears that label: an emptied text box or number
field is not an answer. A multiselect with every box unticked sends no key for
its schema, so name it in `cleared_schemas` to clear it:

```json
{"instance_id": "item_001", "annotations": {}, "cleared_schemas": ["topics"]}
```

The value is the answer for that label, not a container. This nests the label
under the schema and so names no label at all:

```json
{"annotations": {"sentiment": {"positive": "1"}}}
```

Nothing is stored for it. That is the shape annotations are *stored* in, which
makes it the natural first guess. A request where no key can be read is
refused with `400` listing the keys it could not read.

**Request Body (Backend Format):**
```json
{
  "instance_id": "item_001",
  "schema": "sentiment",
  "type": "label",
  "state": [
    {"name": "positive", "value": "1"},
    {"name": "negative", "value": "0"}
  ]
}
```

**Response (Success):**
```json
{
  "status": "success",
  "processing_time_ms": 15,
  "performance_metrics": {
    "total_annotations": 50,
    "session_duration": 1800
  }
}
```

**Response (With Quality Control Feedback):**
```json
{
  "status": "success",
  "processing_time_ms": 12,
  "qc_result": {
    "type": "gold_standard",
    "correct": false,
    "gold_label": {"sentiment": "positive"},
    "explanation": "Strong positive language indicates positive sentiment."
  }
}
```

**Response (Attention Check Warning):**
```json
{
  "status": "success",
  "warning": true,
  "warning_message": "Please read items carefully before answering.",
  "qc_result": {
    "type": "attention_check",
    "passed": false,
    "warning": true
  }
}
```

**Response (Blocked):**
```json
{
  "status": "blocked",
  "message": "You have been blocked due to too many incorrect responses."
}
```

### Clear Span Annotations
```http
POST /api/spans/{instance_id}/clear
```

Clears all span annotations for an instance.

**Response:**
```json
{
  "status": "success",
  "cleared_count": 3
}
```

### Navigate to Instance
```http
POST /go_to
Content-Type: application/x-www-form-urlencoded
```

Moves the annotator to an item by its position in their queue. `go_to` is a
form field holding a 0-based integer index, not an instance id. Any value that
does not parse as an integer gets a 400 with
`{"status": "error", "message": "go_to must be an item number"}`. An index
outside the queue leaves the position unchanged. The response is the rendered
annotation page.

**Request Body:**
```
go_to=4
```

To move by action, post to `/annotate` instead. It takes `action` as a form
field or in a JSON body: `next_instance`, `prev_instance`, or `go_to` together
with a `go_to` index. Moving forward is refused while the current item is
missing a required answer.

```http
POST /annotate
Content-Type: application/json
```

```json
{
  "action": "go_to",
  "go_to": 4
}
```

---

## Schema Information

### Get Annotation Schemas
```http
GET /api/schemas
```

Returns information about configured annotation schemas (primarily for span annotations).

**Response:**
```json
{
  "entities": {
    "name": "entities",
    "description": "Named entity recognition",
    "labels": ["PERSON", "ORGANIZATION", "LOCATION"],
    "type": "span"
  },
  "sentiment_spans": {
    "name": "sentiment_spans",
    "description": "Sentiment-bearing phrases",
    "labels": ["positive", "negative"],
    "type": "span"
  }
}
```

### Get Label Colors
```http
GET /api/colors
```

Returns the color mapping for annotation labels.

**Response:**
```json
{
  "entities": {
    "PERSON": "#ff6b6b",
    "ORGANIZATION": "#4ecdc4",
    "LOCATION": "#45b7d1"
  }
}
```

### Get Keyword Highlights
```http
GET /api/keyword_highlights/{instance_id}
```

Returns admin-defined keyword matches found in the instance text. Keywords are configured via `keyword_highlights_file` in the config.

**Parameters:**
- `instance_id` (path): The ID of the instance to get keyword highlights for

**Response:**
```json
{
  "instance_id": "item_1",
  "keywords": [
    {
      "label": "positive",
      "start": 10,
      "end": 19,
      "text": "excellent",
      "reasoning": "Keyword: excel* → positive",
      "schema": "sentiment",
      "color": "rgba(34, 197, 94, 0.8)"
    },
    {
      "label": "negative",
      "start": 45,
      "end": 53,
      "text": "terrible",
      "reasoning": "Keyword: terrible → negative",
      "schema": "sentiment",
      "color": "rgba(239, 68, 68, 0.8)"
    }
  ]
}
```

**Response Fields:**
| Field | Description |
|-------|-------------|
| `instance_id` | The instance ID |
| `keywords` | Array of keyword matches found in the text |
| `keywords[].label` | The label associated with this keyword |
| `keywords[].start` | Character offset where the match starts |
| `keywords[].end` | Character offset where the match ends |
| `keywords[].text` | The actual matched text from the instance |
| `keywords[].reasoning` | Description of the keyword pattern that matched |
| `keywords[].schema` | The annotation schema this keyword belongs to |
| `keywords[].color` | RGBA color string for rendering the highlight |

**Notes:**
- Returns empty `keywords` array if no `keyword_highlights_file` is configured
- Keywords are sorted by start position
- Duplicate matches at the same position are deduplicated
- Colors are taken from `ui.spans.span_colors` config or auto-assigned

---

## Admin API Endpoints

Admin endpoints require admin privileges or the admin API key, sent as an
`X-API-Key` header. The key is `admin_api_key` in the config, or the one
Potato generates into `admin_api_key.txt` in the task directory (see
[the admin dashboard](../administration/admin_dashboard.md)).

### Health Check
```http
GET /admin/health
```

**Response:**
```json
{
  "status": "healthy",
  "timestamp": "2024-01-15T10:30:00Z",
  "version": "2.0.0"
}
```

### Dashboard Overview
```http
GET /admin/api/overview
```

**Response:**
```json
{
  "overview": {
    "over_collected_items": 0,
    "over_collected_item_ids": [],
    "total_users": 25,
    "active_users": 10,
    "completed_users": 4,
    "total_annotations": 5000,
    "total_items": 1000,
    "items_with_annotations": 450,
    "completion_percentage": 45.0,
    "total_assignments": 5200,
    "total_working_time": "12h 30m",
    "total_working_seconds": 45000,
    "average_annotations_per_item": 5.0
  },
  "config": {
    "annotation_task_name": "Sentiment",
    "max_annotations_per_user": "Unlimited",
    "max_annotations_per_item": 3,
    "assignment_strategy": "random",
    "debug_mode": false
  }
}
```

`completion_percentage` is `items_with_annotations / total_items * 100`,
rounded to one decimal. `over_collected_items` counts items holding more
annotations than `max_annotations_per_item` allows; `over_collected_item_ids`
lists the first 20.

### Get Annotators
```http
GET /admin/api/annotators
```

**Response:**
```json
{
  "annotators": [
    {
      "user_id": "user1",
      "annotations_count": 200,
      "current_phase": "annotation",
      "last_active": "2024-01-15T10:30:00Z",
      "assigned_items": 250,
      "completed_items": 200
    }
  ],
  "total_count": 25
}
```

### Get Instances
```http
GET /admin/api/instances
```

**Query Parameters:**
- `status` - Filter by status (completed, in_progress, unassigned)
- `limit` - Maximum number of results (default: 100)
- `offset` - Pagination offset

**Response:**
```json
{
  "instances": [
    {
      "id": "item_001",
      "text_preview": "The quick brown fox...",
      "annotations_count": 3,
      "status": "completed"
    }
  ],
  "total_count": 1000
}
```

### Get Configuration
```http
GET /admin/api/config
```

**Response:** the assignment settings in use now.
```json
{
  "max_annotations_per_user": 10,
  "max_annotations_per_item": 3,
  "assignment_strategy": "fixed_order",
  "switchable_strategies": ["random", "fixed_order", "least_annotated", "max_diversity"],
  "annotation_task_name": "Sentiment Analysis",
  "debug_mode": false
}
```

### Update Configuration
```http
POST /admin/api/config
Content-Type: application/json
```

**Request Body:** any of the three assignment settings, applied to the
running server. Other keys get a `400`, and a strategy outside
`switchable_strategies` gets a `409`. See
[the admin dashboard](../administration/admin_dashboard.md#9-configuration-tab).
```json
{
  "max_annotations_per_item": 3,
  "assignment_strategy": "least_annotated"
}
```

### Get Annotation History
```http
GET /admin/api/annotation_history
```

**Query Parameters:**
- `user_id` - Filter by user
- `instance_id` - Filter by instance
- `minutes` - Time window in minutes

**Response:**
```json
{
  "history": [
    {
      "user_id": "user1",
      "instance_id": "item_001",
      "action_type": "add_label",
      "schema_name": "sentiment",
      "label_name": "positive",
      "timestamp": "2024-01-15T10:30:00Z"
    }
  ]
}
```

### Get Suspicious Activity
```http
GET /admin/api/suspicious_activity
```

**Response:**
```json
{
  "suspicious_users": [
    {
      "user_id": "user5",
      "flags": ["rapid_submissions", "low_time_per_item"],
      "avg_time_per_item": 2.5,
      "annotations_count": 500
    }
  ]
}
```

### Get Crowdsourcing Data
```http
GET /admin/api/crowdsourcing
```

**Response:**
```json
{
  "summary": {
    "total_workers": 50,
    "prolific_workers": 30,
    "mturk_workers": 15,
    "other_workers": 5
  },
  "prolific": {
    "workers": [...],
    "completion_codes_issued": 28
  },
  "mturk": {
    "workers": [...],
    "hits_completed": 15
  }
}
```

---

## Quality Control API

### Get Quality Control Metrics
```http
GET /admin/api/quality_control
```

**Response:**
```json
{
  "enabled": true,
  "attention_checks": {
    "enabled": true,
    "total_items": 5,
    "total_checks": 150,
    "total_passed": 140,
    "total_failed": 10,
    "by_user": {
      "user1": {
        "passed": 10,
        "failed": 0,
        "pass_rate": 1.0
      },
      "user2": {
        "passed": 8,
        "failed": 2,
        "pass_rate": 0.8
      }
    }
  },
  "gold_standards": {
    "enabled": true,
    "total_items": 10,
    "total_evaluations": 200,
    "total_correct": 170,
    "total_incorrect": 30,
    "by_user": {
      "user1": {
        "correct": 9,
        "total": 10,
        "accuracy": 0.9
      }
    },
    "by_item": {
      "gold_001": {
        "correct": 18,
        "total": 20,
        "accuracy": 0.9
      }
    }
  },
  "auto_promotion": {
    "enabled": true,
    "min_annotators": 3,
    "agreement_threshold": 1.0,
    "promoted_count": 5,
    "promoted_items": [
      {
        "item_id": "item_042",
        "consensus_label": {"sentiment": "positive"},
        "annotator_count": 3,
        "promoted_at": "2024-01-15T10:30:00Z"
      }
    ],
    "candidates": [
      {
        "item_id": "item_055",
        "annotator_count": 2,
        "needed_annotators": 3,
        "schema_agreement": {
          "sentiment": {
            "value": "negative",
            "count": 2,
            "total": 2,
            "agreement": 1.0
          }
        }
      }
    ]
  },
  "pre_annotation": {
    "enabled": true,
    "items_with_predictions": 1000
  }
}
```

### Get Agreement Metrics
```http
GET /admin/api/agreement
```

Agreement over human annotators only. Declared machine annotators are left out
and listed in `machine_annotators_excluded`, with a warning; `/admin/iaa` has
the machine-machine and pooled figures.

**Response:**
```json
{
  "enabled": true,
  "overall": {
    "average_krippendorff_alpha": 0.78,
    "schemas_evaluated": 2,
    "interpretation": "Tentative agreement",
    "average_cohen_kappa": 0.8,
    "average_fleiss_kappa": 0.79
  },
  "by_schema": {
    "sentiment": {
      "krippendorff_alpha": 0.82,
      "metric_type": "nominal",
      "items_evaluated": 100,
      "total_annotations": 300,
      "interpretation": "Good agreement",
      "cohen_kappa": {
        "mean_kappa": 0.8,
        "pairs": [
          {"annotator_a": "ann1", "annotator_b": "ann2", "kappa": 0.8, "n_items": 100}
        ],
        "n_pairs_evaluated": 1,
        "n_pairs_skipped": 0
      },
      "fleiss_kappa": {
        "kappa": 0.79,
        "n_items_evaluated": 100,
        "n_raters": 3,
        "n_categories": 3,
        "interpretation": "Substantial"
      }
    },
    "intensity": {
      "krippendorff_alpha": 0.74,
      "metric_type": "interval",
      "items_evaluated": 100,
      "total_annotations": 300,
      "interpretation": "Tentative agreement"
    },
    "is_sarcastic": {
      "krippendorff_alpha": null,
      "percent_agreement": 1.0,
      "metric_type": "nominal",
      "items_evaluated": 40,
      "total_annotations": 80,
      "interpretation": "Undefined",
      "note": "every annotator gave the same label on every item, so chance agreement is 1 and kappa and alpha are undefined. ..."
    },
    "regions": {
      "error": "Structured answers (steps, segments, regions, glosses, links, chains or events) are scored in the agreement report at /admin/iaa, not here.",
      "see": "/admin/iaa"
    }
  },
  "machine_annotators_excluded": [
    {"user_id": "gpt-labeler", "origin": "gpt-4o (llm)"}
  ],
  "warnings": ["1 declared machine rater(s) are excluded from these figures: gpt-labeler. ..."]
}
```

- `cohen_kappa` (mean of pairwise kappas) and `fleiss_kappa` are computed for
  nominal schemas only. Interval schemas (`likert`, `slider`, `number` with
  numeric answers) report Krippendorff's alpha alone.
- Multi-label schemas (`multiselect`, `hierarchical_multiselect` and
  `card_sort`) have `"metric_type": "masi"`; one capped at a single choice
  (`max_selections: 1`) is scored as nominal instead. Each annotator's
  answer is a set of labels: `krippendorff_alpha` uses MASI distance, so a
  partial overlap counts as partial agreement, and `mean_jaccard` is the mean
  pairwise overlap. They have no kappas, which would treat each set as one
  category. `/admin/iaa` reports the same two figures.
- When every annotator gave the same answer on every item, alpha and both kappas
  are undefined: `krippendorff_alpha` is `null`, `percent_agreement` is `1.0`,
  `interpretation` is `"Undefined"`, and `note` explains it. That schema is left
  out of the `overall` averages.
- `overall.average_cohen_kappa` and `overall.average_fleiss_kappa` average the
  schemas that have a kappa value, and appear only when at least one does.
- Structured schemes (segments, regions, steps, spatial, grounding, episode,
  caption and gloss answers, span links, coreference chains and events) are not
  scored here. Their entry has an `error` and
  `"see": "/admin/iaa"`.
- A schema with no item reaching `agreement_metrics.min_overlap` annotators
  (default 2) has an `error` and `items_count` instead.

---

## AI Assistant API

### Get AI Suggestion
```http
GET /get_ai_suggestion?annotationId={annotation_index}&aiAssistant={ai_assistant_type}
```

**Response:**
```json
{
  "suggestion": "Based on the text, this appears to be positive sentiment.",
  "confidence": 0.85,
  "labels": {
    "sentiment": "positive"
  }
}
```

### Get AI Assistant Help
```http
GET /api/ai_assistant?instance_id={instance_id}&schema={schema_name}
```

**Response:**
```json
{
  "html": "<div class='ai-hint'>This text expresses positive sentiment...</div>",
  "suggestions": [
    {
      "schema": "sentiment",
      "label": "positive",
      "confidence": 0.9
    }
  ]
}
```

### Code co-occurrence
```http
GET /admin/api/code_cooccurrence?mode=item&schema=codes&min_count=1
```

Pairs of codes that appear together. `mode=item` (the default) counts the
items on which both codes were applied, by any coders. `mode=overlap` counts
only span codes, on items where one coder's spans of the two codes overlap on
the same field. Each item counts once per pair in both modes. `schema`
restricts to one scheme; `min_count` drops rarer pairs.

**Response:** `codes`, `pairs` (`code_a`, `code_b`, `count`), `code_counts`
(items carrying each code), `n_instances`, `mode`. Codes are written
`scheme::name`.

### Codes by attribute (crosstab)
```http
GET /admin/api/code_crosstab?attribute=condition&schema=codes
```

For each code and each value of an item field (or, when the item lacks it,
the item's case attribute), the number of items carrying the code.

**Response:** `codes`, `values`, `cells` (`code`, `value`, `count`),
`value_totals` (items per value), `code_totals` (items per code),
`n_instances`.

The admin dashboard's **Codes** tab draws both as tables.

### Agreement by code
```http
GET /admin/api/code_agreement?schema=codes&coder=alice&coder=bob
```

Intercoder agreement per code, over the items two or more coders saved.
Without `coder`, every coder takes part; two `coder` values give that pair.
`kappa` is Cohen's kappa per coder pair averaged over the pairs; `alpha` is
Krippendorff's alpha over all coders. Every coder who saved an item takes
part on it, for whole-item codes as for span codes.

**Response:** `codes`, each with `code`, `kind` (`span` or `item`), `unit`
(`character` or `item`), `kappa`, `alpha`, `percent_agreement`, `overlap`
(each `null` when undefined), `items_coded` and `coders`; plus `coders` and
`n_items_compared`.

### Coding comparison
```http
GET /admin/api/code_comparison?coder_a=alice&coder_b=bob
GET /admin/api/code_comparison?coder_a=alice&coder_b=bob&instance_id=t1
```

Without `instance_id`: `items`, the items both coders saved, each with
`a_only`, `b_only` and `both` (characters) and `codes_differing`, most
different first. With it: `fields`, each with `text` and per-code `ranges`
(`start`, `end`, `state` of `both`, `a` or `b`), and `item_codes` (whole-item
codes with whether each coder applied them). `400` for a missing or repeated
coder, `404` for an unknown coder or an item they did not both save.

### Auto-coding and word queries
```http
GET  /api/codebook/autocode/preview?kind=search&q=commut&code=codes::access%20barriers
POST /api/codebook/autocode            {"kind": "speaker", "q": "Pat", "code": "themes::cost", "instance_ids": ["t1"]}
GET  /api/codebook/autocode/runs
POST /api/codebook/autocode/<run_id>/undo
GET  /api/codebook/speakers
GET  /api/codebook/words?code=codes::cost&stopwords=0
GET  /api/codebook/kwic?q=commute
```

Auto-coding needs QDA Mode and a signed-in coder (`403` without QDA Mode,
`401` without a session); `code` must name a code of a codebook-backed span
or multiselect scheme. Preview returns `matches` (`instance_id`, `start`,
`end`, `text`, `before`, `after`, `already`, `in_queue`), `total`, `items`,
`new`, and `out_of_reach` (the matching items outside your queue; always 0
unless you are an admin or adjudicator, since an annotator may not learn
what other items contain). Apply returns `run_id`, `coded`, `items`,
`already_coded`, `claimed` and `refused`; more than 2,000 matches is `413`.
Undo returns `removed`; an unknown run, or another coder's, is `404`, and a
run already undone is `409`. See
[QDA Mode](../advanced/qda.md#code-all-matches).

### Coded segments
```http
GET /api/codebook/segments?code=codes::cost%20concerns&limit=100
```

Every passage coded with a code, across items, with its surrounding text.
Needs a signed-in session or the admin key. A signed-in annotator gets only
their own segments; an admin or adjudicator gets everyone's. See
[QDA Mode](../advanced/qda.md#coded-segments) for the parameters and fields.

---

## User State Endpoints (Admin)

### Get User State
```http
GET /admin/user_state/{user_id}
```

**Response:**
```json
{
  "user_id": "user1",
  "current_phase": "annotation",
  "current_instance_index": 45,
  "instance_id_ordering": ["item_001", "item_002", ...],
  "assigned_count": 100,
  "completed_count": 45,
  "annotation_history": [...]
}
```

### Get All Users
```http
GET /admin/system_state
```

**Response:**
```json
{
  "users": {
    "user1": {
      "phase": "annotation",
      "annotations": 200,
      "last_active": "2024-01-15T10:30:00Z"
    }
  },
  "items": {
    "total": 1000,
    "assigned": 800,
    "completed": 500
  }
}
```

---

## Item State Endpoints (Admin)

### Get All Items
```http
GET /admin/all_instances
```

**Response:**
```json
{
  "instances": [
    {
      "id": "item_001",
      "text": "The quick brown fox...",
      "assigned_to": ["user1", "user2"],
      "annotations_count": 2
    }
  ]
}
```

### Get Item State
```http
GET /admin/item_state/{item_id}
```

**Response:**
```json
{
  "id": "item_001",
  "text": "The quick brown fox jumps over the lazy dog.",
  "data": {
    "id": "item_001",
    "text": "The quick brown fox jumps over the lazy dog.",
    "metadata": {...}
  },
  "assigned_to": ["user1", "user2"],
  "annotations": {
    "user1": {
      "sentiment": {"positive": "1"}
    },
    "user2": {
      "sentiment": {"positive": "1"}
    }
  }
}
```

---

## Media Endpoints

### Get Audio Waveform
```http
GET /api/waveform/{cache_key}
```

Returns cached waveform data for audio annotation.

### Generate Audio Waveform
```http
POST /api/waveform/generate
Content-Type: application/json
```

**Request Body:**
```json
{
  "audio_url": "https://example.com/audio.mp3"
}
```

**Response:**
```json
{
  "cache_key": "abc123",
  "waveform_url": "/api/waveform/abc123"
}
```

### Proxy Audio
```http
GET /api/audio/proxy?url={encoded_audio_url}
```

Proxies external audio files to handle CORS issues.

### Get Video Metadata
```http
POST /api/video/metadata
Content-Type: application/json
```

**Request Body:**
```json
{
  "video_url": "https://example.com/video.mp4"
}
```

**Response:**
```json
{
  "duration": 120.5,
  "width": 1920,
  "height": 1080,
  "fps": 30
}
```

---

## Behavioral Tracking API

### Track Interactions
```http
POST /api/track_interactions
Content-Type: application/json
```

Records batched interaction events from the frontend (mouse clicks, focus time, scroll depth).

### Track AI Usage
```http
POST /api/track_ai_usage
Content-Type: application/json
```

Records AI assistance requests, responses, and user decisions for analytics.

### Track Annotation Change
```http
POST /api/track_annotation_change
Content-Type: application/json
```

Records annotation changes from the frontend (select, deselect, update, clear actions).

### Get Behavioral Data
```http
GET /api/behavioral_data/{instance_id}
```

Returns behavioral data for a specific instance (interaction events, timing, AI usage).

---

## Option Highlighting API

### Get Option Highlighting Config
```http
GET /api/option_highlights/config
```

Returns the option highlighting configuration for AI-suggested labels.

### Trigger Option Highlight Prefetch
```http
POST /api/option_highlights/prefetch
```

Triggers prefetching of option highlights for upcoming items.

### Get Option Highlights
```http
GET /api/option_highlights/{annotation_id}
```

Returns AI-suggested option highlights for a specific annotation scheme index.

---

## Entity Linking API

### Search Knowledge Base
```http
GET /api/entity_linking/search?query={query}&kb={kb_name}
```

Searches a configured knowledge base for entities matching the query.

### Get Entity Details
```http
GET /api/entity_linking/entity/{kb_name}/{entity_id}
```

Returns detailed information about a specific entity from a knowledge base.

### Get Configured Knowledge Bases
```http
GET /api/entity_linking/configured_kbs
```

Returns the list of configured knowledge bases.

### Update Span with Entity Link
```http
POST /api/entity_linking/update_span
Content-Type: application/json
```

Updates a span annotation with entity linking information.

---

## Link and Event Annotation API

### Get Links
```http
GET /api/links/{instance_id}
```

Returns link annotations (span relationships) for a specific instance.

### Delete Link
```http
DELETE /api/links/{instance_id}/{link_id}
```

Deletes a specific link annotation.

### Get Events
```http
GET /api/events/{instance_id}
```

Returns event annotations for a specific instance.

### Delete Event
```http
DELETE /api/events/{instance_id}/{event_id}
```

Deletes a specific event annotation.

---

## Span API

### Get Span Data
```http
GET /api/spans/{instance_id}
```

Returns text content and existing span annotations for an instance.

### Clear Spans
```http
DELETE /api/spans/{instance_id}/clear
```

Clears all span annotations for an instance.

### Get Span Colors
```http
GET /api/colors
```

Returns the color mapping for span labels.

---

## Chat Support API

### Send Chat Message
```http
POST /api/chat/send
Content-Type: application/json
```

Sends a message to the LLM chat assistant and returns the response.

### Get Chat History
```http
GET /api/chat/history?instance_id={instance_id}
```

Returns chat history for a specific instance.

### Get Chat Config
```http
GET /api/chat/config
```

Returns chat UI configuration.

---

## Agent Chat API

### Send Agent Message
```http
POST /agent_chat/send
Content-Type: application/json
```

Sends a message to the agent and returns a response.

### Finish Agent Chat
```http
POST /agent_chat/finish
```

Finishes the chat and stores the conversation for the current annotator and item. Other annotators of the same item are not affected.

### Get Agent Chat Status
```http
GET /agent_chat/status
```

Returns the current agent chat session status (for page refresh recovery).

---

## ICL Labeling API (Admin)

### Get ICL Status
```http
GET /admin/api/icl/status
```

Returns ICL labeler status and statistics.

### Get ICL Examples
```http
GET /admin/api/icl/examples?schema={schema_name}
```

Returns current high-confidence examples, optionally filtered by schema.

### Get ICL Predictions
```http
GET /admin/api/icl/predictions?schema={schema_name}&status={status}&limit={limit}
```

Returns LLM predictions with filtering options.

### Get ICL Accuracy
```http
GET /admin/api/icl/accuracy
```

Returns accuracy metrics for ICL labeling.

### Trigger ICL Operation
```http
POST /admin/api/icl/trigger
Content-Type: application/json
```

**Request Body:**
```json
{
  "action": "refresh_examples | batch_label | save_state"
}
```

### Record ICL Verification
```http
POST /api/icl/record_verification
Content-Type: application/json
```

Records human verification of an LLM prediction.

---

## Adjudication API

### Get Adjudication Queue
```http
GET /adjudicate/api/queue
```

Returns the adjudication queue (items needing adjudication).

### Get Adjudication Item
```http
GET /adjudicate/api/item/{instance_id}
```

Returns full item detail for adjudication review.

### Submit Adjudication Decision
```http
POST /adjudicate/api/submit
Content-Type: application/json
```

Submits an adjudication decision.

### Get Adjudication Stats
```http
GET /adjudicate/api/stats
```

Returns adjudication progress statistics.

### Skip Adjudication Item
```http
POST /adjudicate/api/skip/{instance_id}
```

Skips an adjudication item.

### Get Next Adjudication Item
```http
GET /adjudicate/api/next
```

Returns the next adjudication item in the queue.

### Get Similar Items
```http
GET /adjudicate/api/similar/{instance_id}
```

Returns similar items for a specific instance (lazy-loading).

### Admin Adjudication Overview
```http
GET /admin/api/adjudication
```

Returns admin dashboard overview of adjudication status.

---

## BWS / IBWS Scoring API (Admin)

### Get BWS Scoring Status
```http
GET /admin/api/bws_scoring
```

Returns current BWS (Best-Worst Scaling) scoring status and cached scores.

### Generate BWS Scores
```http
POST /admin/api/bws_scoring/generate
```

Generates BWS scores from current annotations.

### Get IBWS Status
```http
GET /admin/api/ibws_status
```

Returns current IBWS (Iterative Best-Worst Scaling) round status and progress.

### Get IBWS Ranking
```http
GET /admin/api/ibws_ranking
```

Returns current IBWS ordinal ranking.

---

## MACE API (Admin)

### Get MACE Overview
```http
GET /admin/api/mace/overview
```

Returns MACE (Multiple Annotator Competence Estimation) results overview.

### Get MACE Predictions
```http
GET /admin/api/mace/predictions?schema={schema_name}&instance_id={instance_id}
```

Returns MACE predicted labels, optionally filtered by schema and instance.

### Trigger MACE Computation
```http
POST /admin/api/mace/trigger
```

Manually triggers a MACE recomputation.

---

## Embedding Visualization API (Admin)

### Get Visualization Data
```http
GET /admin/api/embedding_viz/data
```

Returns visualization data for the embedding scatter plot.

### Reorder Queue from Embeddings
```http
POST /admin/api/embedding_viz/reorder
Content-Type: application/json
```

Reorders the annotation queue based on selected instances in the visualization.

### Refresh Embeddings
```http
POST /admin/api/embedding_viz/refresh
```

Forces re-computation of embeddings and UMAP projection.

### Get Embedding Stats
```http
GET /admin/api/embedding_viz/stats
```

Returns embedding visualization statistics.

---

## Export API (Admin)

### List Export Formats
```http
GET /admin/api/export/formats
```

Returns available export formats with metadata.

### Run Export
```http
POST /admin/api/export
Content-Type: application/json
```

Runs an export in the requested format and returns the result.

The body takes `format` (required), `output` and `options`. Files are written
under `<output_annotation_dir>/exports/`: with no `output` they go to
`exports/<format>/`, and an `output` must name a folder inside `exports/`
(it is always a folder, even when the name ends in `.jsonl`).
Any other path is refused with a 400. For `huggingface`, `output` is the Hub
repo id (`org/name`).

---

## Admin Analytics API

### Get Behavioral Analytics
```http
GET /admin/api/behavioral_analytics
```

Returns behavioral analytics data for all annotators (AI usage, interaction types, suspicion scores).

### Get Stale Assignments
```http
GET /admin/api/stale_assignments
```

Returns a list of stale instance assignments (assigned but not annotated past timeout).

### Reclaim Instance
```http
POST /admin/api/reclaim_instance
Content-Type: application/json
```

Manually reclaims a specific instance assignment from a user.

### Set User Instances
```http
POST /admin/api/user/{username}/set_instances
Content-Type: application/json
```

Sets the maximum number of instances for a specific user.

### Get Question Analytics
```http
GET /admin/api/questions
```

Returns aggregate analysis data for all annotation schemas/questions.

---

## Schema API

### Get Annotation Schemas
```http
GET /api/schemas
```

Returns annotation schema information for the current configuration.

---

## Error Responses

All endpoints may return error responses in the following format:

```json
{
  "error": "Description of the error"
}
```

Common HTTP status codes:
- `400` - Bad Request (invalid parameters)
- `401` - Unauthorized (no session or invalid credentials)
- `403` - Forbidden (insufficient permissions)
- `404` - Not Found (resource doesn't exist)
- `500` - Internal Server Error

---

## Example: Complete Annotation Flow

Here's an example of a complete annotation flow using the API:

```python
import requests

BASE_URL = "http://localhost:8000"
session = requests.Session()

# 1. Login
session.post(f"{BASE_URL}/auth", data={
    "username": "annotator1",
    "password": "password123"
})

# 2. Get current instance
response = session.get(f"{BASE_URL}/api/current_instance")
instance_info = response.json()
instance_id = instance_info["instance_id"]

# 3. Get instance content
response = session.get(f"{BASE_URL}/api/spans/{instance_id}")
content = response.json()
print(f"Text: {content['text']}")

# 4. Submit annotation
response = session.post(f"{BASE_URL}/updateinstance", json={
    "instance_id": instance_id,
    "annotations": {
        "sentiment:positive": "1"
    }
})
result = response.json()
print(f"Status: {result['status']}")

# 5. Navigate to next instance
session.post(f"{BASE_URL}/annotate", json={
    "action": "next_instance"
})

# 6. Repeat steps 2-5 until done
```

---

## Example: Admin Monitoring

```python
import requests

BASE_URL = "http://localhost:8000"
HEADERS = {"X-API-Key": "your_admin_api_key"}

# Get overview
overview = requests.get(f"{BASE_URL}/admin/api/overview", headers=HEADERS).json()
print(f"Progress: {overview['overview']['completion_percentage']:.1f}%")

# Get annotator stats
annotators = requests.get(f"{BASE_URL}/admin/api/annotators", headers=HEADERS).json()
for a in annotators["annotators"]:
    print(f"{a['user_id']}: {a['completed_items']}/{a['assigned_items']}")

# Get agreement metrics
agreement = requests.get(f"{BASE_URL}/admin/api/agreement", headers=HEADERS).json()
print(f"Agreement: α = {agreement['overall']['average_krippendorff_alpha']:.3f}")

# Get quality control metrics
qc = requests.get(f"{BASE_URL}/admin/api/quality_control", headers=HEADERS).json()
if qc["attention_checks"]["enabled"]:
    pass_rate = qc["attention_checks"]["total_passed"] / qc["attention_checks"]["total_checks"]
    print(f"Attention check pass rate: {pass_rate*100:.1f}%")
```

---

## WebSocket Events (Future)

Currently, Potato uses polling for real-time updates. WebSocket support may be added in future versions for:
- Real-time annotation updates
- Live progress notifications
- Collaborative annotation features
