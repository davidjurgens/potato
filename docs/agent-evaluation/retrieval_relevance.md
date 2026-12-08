# Retrieval Relevance

A `retrieval_relevance` scheme shows the documents a RAG agent retrieved and
asks the annotator to grade each one. The grades are the relevance labels the
[retrieval metrics](evaluators.md#retrieval-metrics) score against, so a team
can measure retrieval precision, recall, nDCG and MRR from their own
judgements instead of writing `relevant_ids` by hand.

## Where the documents come from

The scheme reads the item's `retrieval` field: a list of retrieval sets, one per
search. The trace converters fill it from OpenTelemetry retriever spans
(OpenInference `retrieval.documents.*` attributes) and LangSmith retriever
runs, so traces sent to `/api/traces/otel` or the LangSmith webhook already
carry it. Data loaded from a file can supply it directly:

```json
{"id": "q1", "question": "How long is the X200 warranty?",
 "retrieval": [
   {"kind": "document", "stage": "retrieved", "ranked": true, "status": "available",
    "query": "X200 warranty",
    "items": [{"id": "doc-warranty", "content": "The X200 carries a two-year warranty.", "score": 0.91},
              {"id": "doc-faq", "content": "Shipping takes 3-5 days.", "score": 0.44}]}
 ]}
```

Each search is listed with its query, and each document with its rank, id,
score and text. A search recorded as `status: "unavailable"` says its results were not
recorded and offers nothing to grade.

## Configuration

```yaml
annotation_schemes:
  - annotation_type: retrieval_relevance
    name: doc_relevance
    description: "Does each document help answer the question?"
    retrieval_key: retrieval        # item field holding the sets (default: retrieval)
    grades:                         # optional; lowest first (default: Not relevant, Relevant)
      - "Irrelevant"
      - "Somewhat"
      - "Relevant"
      - "Highly relevant"
```

| Key | Default | Meaning |
|---|---|---|
| `retrieval_key` | `retrieval` | The item field holding the retrieval sets |
| `grades` | Not relevant, Relevant | 2 to 5 grade names, lowest first; the first is grade 0 |

With an `agent_trace` display, the turn that shows a search also lists its
documents in a collapsed panel under the turn text, so the annotator can read them
in the trace's order.

## Grading

Click a grade to set it; click it again to clear it. A grade belongs to a
document id, not a row: chunks of one document share the document's id, and grading one
grades all of them, which is how the metrics count them. The line above the
list counts the ids judged so far.

Only judged documents are stored. The metrics count an unjudged document as not
relevant, the usual rule for pooled judgements, so a partly graded list lowers
precision rather than being skipped.

An annotator's grades for one item are stored as one JSON value:

```json
{"v": 1, "kind": "retrieval_relevance",
 "relevance": {"doc-warranty": 1, "doc-faq": 0}}
```

A save that grades an id the item did not retrieve, or uses a grade outside the
configured scale, returns an error and stores nothing.

## From grades to metrics

1. Curate a dataset from the task with annotations
   ([Datasets & Experiments](datasets_and_experiments.md)). Several annotators'
   grades are combined per document: each takes the lower median of the grades
   it was given, so a tie between relevant and not relevant counts as not
   relevant. The aggregation metadata records the agreement on each document.
   The median is taken over the annotators who graded that document, so a
   document one annotator skipped takes the others' grade.
2. Run an experiment with the retrieval metrics. They find the grades under the
   scheme's name in `reference_outputs`:

   ```python
   evaluators = [
       {"name": "set_precision"},
       {"name": "set_recall"},
       {"name": "ndcg_at_k", "params": {"k": 5}},
       {"name": "mrr"},
   ]
   ```

   With two relevance schemes in one task, name the one to read with
   `"params": {"labels_key": "doc_relevance"}`.

Without a target, an experiment scores the curated item itself, whose
`retrieval` field holds what the agent retrieved. With a target that reruns the
agent, the new run's retrieval is scored against the same grades; documents it
retrieves that nobody graded count as not relevant. A rerun that finds new
documents can therefore score lower precision with retrieval no worse than
before. Each metric's metadata gives `judged` and `unjudged`, the counts of the
retrieved ids it scored that do and do not have a grade; a large `unjudged`
means the run needs grading before its score can be compared.

## Example

`examples/agent-traces/rag-evaluation/` grades each retrieved document on four
levels, alongside faithfulness, completeness and citation checks:

```bash
python potato/flask_server.py start examples/agent-traces/rag-evaluation/config.yaml -p 8000
```

## Troubleshooting

- **"This item has no retrieved documents."** The item has no list under
  `retrieval_key`. Check the field name, and that the trace's retriever spans
  carry documents.
- **A save is refused with "judges N item(s) this item did not retrieve".**
  The item's retrieval changed after it was graded (a re-ingested trace with
  different ids). Grade it again: the page drops grades for ids the item no
  longer shows, so the next save sends a clean answer. Until then the stored
  answer keeps the old ids, and those grades name documents the item no longer
  shows.
- **A metric scores None with "relevance labels under several schemes".** Set
  `labels_key` to the scheme to read.

## Related

- [Programmatic Evaluators](evaluators.md#retrieval-metrics)
- [Datasets & Experiments](datasets_and_experiments.md)
- [Agent Traces](agent_traces.md)
