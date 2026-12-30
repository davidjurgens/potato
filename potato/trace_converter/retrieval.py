"""
Retrieved documents as typed data on a trace.

A retrieval step used to reach a trace as text at best (LangSmith retriever
runs kept only an ``output`` string, OpenInference ``retrieval.documents.*``
attributes were not read), so nothing could score what an agent retrieved.
Converters now record each retrieval as a *set*:

    {"kind": "document", "stage": "retrieved", "ranked": true,
     "status": "available", "query": "...", "run_id": "<span or run id>",
     "items": [{"id": "...", "content": "...", "score": 0.82}, ...]}

- ``status`` "available" with no items is an observed empty result; a set that
  could not be read is "unavailable" and metrics skip it rather than score a
  shortened list.
- ``ranked`` says the list order is the retriever's ranking; rank metrics
  (nDCG, MRR) skip unranked sets.
- A trace carries its sets in ``retrieval`` (a list), and the turn that shows
  the step carries ``retrieval_index`` into that list.

``retrieval_sets(obj)`` finds the sets in any shape an evaluator is handed.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional

_OI_DOC = re.compile(r"^retrieval\.documents\.(\d+)\.document\.(id|content|score|metadata)$")


def retrieval_set(items: Iterable[Dict[str, Any]], *, kind: str = "document",
                  stage: str = "retrieved", ranked: bool = True, query: str = "",
                  run_id: str = "", status: str = "available") -> Dict[str, Any]:
    return {"kind": kind, "stage": stage, "ranked": bool(ranked), "status": status,
            "query": query or "", "run_id": str(run_id or ""), "items": list(items)}


def _metadata(value: Any) -> Dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _score(value: Any) -> Optional[float]:
    try:
        return float(value) if value is not None and value != "" else None
    except (TypeError, ValueError):
        return None


def _present(value: Any) -> bool:
    return value is not None and value != ""


def _item(doc_id: Any, content: Any, score: Any, metadata: Dict[str, Any], index: int) -> Dict:
    """One retrieved item. Its id is the document's own id, else the metadata's
    id or doc_id, else its source (a file name). Several chunks of one file then
    share an id, and relevance labels name the file, not the chunk."""
    item_id = next((v for v in (doc_id, metadata.get("id"), metadata.get("doc_id"),
                                metadata.get("source")) if _present(v)), None)
    item = {"id": str(item_id) if item_id is not None else f"#{index}",
            "content": "" if content is None else str(content)}
    score = _score(score if score is not None else metadata.get("score"))
    if score is not None:
        item["score"] = score
    if metadata.get("document_id"):
        item["document_id"] = str(metadata["document_id"])
    return item


def items_from_openinference(attrs: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    """Items from ``retrieval.documents.<i>.document.*`` attributes, or None."""
    docs: Dict[int, Dict[str, Any]] = {}
    for key, value in attrs.items():
        m = _OI_DOC.match(key)
        if m:
            docs.setdefault(int(m.group(1)), {})[m.group(2)] = value
    if not docs:
        # Some exporters send the whole list as one structured attribute.
        whole = attrs.get("retrieval.documents")
        if isinstance(whole, str):
            try:
                whole = json.loads(whole)
            except ValueError:
                whole = None
        if not isinstance(whole, list):
            return None
        # An explicit empty list records a search with no hits.
        docs = {i: (d.get("document", d) if isinstance(d, dict) else {"content": d})
                for i, d in enumerate(whole)}
    return [_item(d.get("id"), d.get("content"), d.get("score"), _metadata(d.get("metadata")), i)
            for i, d in sorted(docs.items())]


def items_from_langchain(documents: Any) -> Optional[List[Dict[str, Any]]]:
    """Items from LangChain ``Document`` dicts (``page_content``, ``metadata``)."""
    if not isinstance(documents, list):
        return None
    items = []
    for i, doc in enumerate(documents):
        if isinstance(doc, dict):
            meta = _metadata(doc.get("metadata"))
            items.append(_item(doc.get("id"), doc.get("page_content", doc.get("content")),
                               doc.get("score"), meta, i))
        else:
            items.append(_item(None, doc, None, {}, i))
    return items


def summary(rset: Dict[str, Any]) -> str:
    """The line a reader sees for a retrieval step."""
    items = rset.get("items") or []
    ids = ", ".join(i.get("id", "") for i in items[:5])
    more = f" (+{len(items) - 5} more)" if len(items) > 5 else ""
    query = f' for "{rset["query"]}"' if rset.get("query") else ""
    if rset.get("status") != "available":
        return f"Retrieval{query}: results not recorded"
    return f"Retrieved {len(items)} {rset.get('kind', 'document')}(s){query}: {ids}{more}"


#: The ``kind`` an annotator's relevance answer carries (the
#: ``retrieval_relevance`` scheme), so aggregation and the metrics can find it
#: among other schemes' answers without knowing the scheme's name.
RELEVANCE_ANSWER_KIND = "retrieval_relevance"


def parse_relevance_answer(value: Any) -> Optional[Dict[str, int]]:
    """The ``{item_id: grade}`` map in a stored relevance answer, or None.

    Accepts the stored JSON string, the parsed dict, or a scheme's
    ``{label: value}`` map holding one of those (how annotations are read
    back). Only items the annotator judged are present; an unjudged item is
    not a 0.
    """
    if isinstance(value, dict) and value.get("kind") != RELEVANCE_ANSWER_KIND:
        inner = [v for v in value.values() if isinstance(v, (str, dict))]
        return parse_relevance_answer(inner[0]) if len(inner) == 1 else None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if not isinstance(value, dict) or value.get("kind") != RELEVANCE_ANSWER_KIND:
        return None
    grades = value.get("relevance")
    if not isinstance(grades, dict):
        return None
    out = {}
    for item_id, grade in grades.items():
        if isinstance(grade, int) and not isinstance(grade, bool):
            out[str(item_id)] = grade
    return out


def item_ids(sets: Optional[List[Dict[str, Any]]]) -> List[str]:
    """Every item id in the sets, once each, in the order first seen."""
    seen, out = set(), []
    for s in sets or []:
        for item in s.get("items") or []:
            if isinstance(item, dict):
                item_id = str(item.get("id", ""))
                if item_id and item_id not in seen:
                    seen.add(item_id)
                    out.append(item_id)
    return out


def retrieval_sets(obj: Any) -> Optional[List[Dict[str, Any]]]:
    """The retrieval sets in whatever an evaluator was handed, or None if none.

    Accepts a trace dict (``retrieval``, or ``steps`` with a ``retrieval``
    each), a list of sets, a single set, or a plain list of ids (one ranked
    set). None means no retrieval was observed, which is not the same as an
    observed empty result.
    """
    if isinstance(obj, dict):
        if isinstance(obj.get("retrieval"), list):
            return [s for s in obj["retrieval"] if isinstance(s, dict)]
        if "items" in obj and isinstance(obj.get("items"), list):
            return [obj]
        steps = obj.get("steps")
        if isinstance(steps, list):
            found = [s["retrieval"] for s in steps
                     if isinstance(s, dict) and isinstance(s.get("retrieval"), dict)]
            return found or None
        return None
    if isinstance(obj, list) and obj:
        if all(isinstance(s, dict) and "items" in s for s in obj):
            return list(obj)
        if all(isinstance(s, (str, int)) for s in obj):
            return [retrieval_set({"id": str(s), "content": ""} for s in obj)]
    return None
