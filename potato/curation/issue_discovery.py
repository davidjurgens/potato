"""
Issue discovery from judge rationales.

The clustering in :mod:`potato.curation.discovery` groups whole traces, one
cluster each. A failing conversation often fails in several ways at once, and
the judges already said how: every low score carries the judge's reason. This
reads those reasons instead:

1. **Collect** the critiques behind an experiment's low scores (below
   ``threshold``), with the evaluator (the component) that wrote each.
2. **Synthesize** the recurring issues: a model reads the critiques and names
   the problems that come up more than once, each with a description, merging
   the ones that are the same problem worded differently.
3. **Map** every critiqued example to the issues it shows, several at once if
   so, and count them per evaluator and over the whole system.
4. **Confirm**: each mapped (example, issue) pair, and a sample of the pairs
   the model left out, goes to annotators, who say whether the conversation
   shows the issue. Agreement per issue then says which issues the model
   finds reliably.

Stored as ``<eval store>/issues/<experiment id>.json``.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import random
import time
from collections import Counter
from typing import Any, Callable, Dict, List, Optional

SCHEME = "issue_present"
YES, NO = "yes", "no"
MAX_CRITIQUES = 500
MAX_SYNTHESIS_CHARS = 40000
BATCH = 20

SCHEME_YAML = (
    "annotation_schemes:\n"
    "  - annotation_type: radio\n"
    f"    name: {SCHEME}\n"
    "    description: \"Does this conversation show the issue?\"\n"
    f"    labels: [{YES}, {NO}]"
)


class IssueProblem(ValueError):
    pass


def critiques(exp, threshold: float = 0.5, keys: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """The judge reasons behind scores below ``threshold``: one per example
    and evaluator, with its comment, evidence and reason joined."""
    out = []
    for result in exp.results:
        for item in result.results or []:
            score, key = item.get("score"), item.get("key")
            if score is None or score >= threshold or (keys and key not in keys):
                continue
            meta = item.get("metadata") or {}
            parts = [str(item.get("comment") or ""), str(meta.get("evidence") or ""),
                     str(meta.get("reason") or "")]
            text = " ".join(p.strip() for p in parts if p and p.strip())
            if text:
                out.append({"example_id": str(result.example_id), "evaluator": str(key),
                            "score": score, "text": text[:2000]})
    return out


def _ask(judge, prompt: str, template: str) -> Dict[str, Any]:
    from potato.evaluators.judge_calls import parse_reply
    endpoint = judge.endpoint
    if endpoint is None:
        raise IssueProblem("issue discovery needs a model: configure ai_support "
                           "(or judge_alignment.ai_support)")
    reply, call = judge.query(prompt, template=template)
    if reply is None:
        raise IssueProblem(f"the model did not answer: {call.error}")
    try:
        data = parse_reply(endpoint, reply)
    except Exception:
        raise IssueProblem("the model's answer was not JSON")
    if not isinstance(data, dict):
        raise IssueProblem("the model's answer was not a JSON object")
    return data


def synthesize(found: List[Dict[str, Any]], judge, max_issues: int = 12,
               seed: int = 0) -> List[Dict[str, str]]:
    """The recurring issues in the critiques. When they are too many to read
    at once, a seeded sample is read."""
    pool = list(found)
    random.Random(seed).shuffle(pool)
    lines, size = [], 0
    for c in pool:
        line = f"- [{c['evaluator']}] {c['text']}"
        if size + len(line) > MAX_SYNTHESIS_CHARS:
            break
        lines.append(line)
        size += len(line) + 1
    prompt = "\n".join([
        "These are critiques an evaluator wrote about an AI agent's failed conversations.",
        f"Name the recurring issues in them: at most {max_issues}, each a problem that "
        "comes up in more than one critique. Merge issues that are the same problem "
        "worded differently. Name each in a few words and describe it in one sentence "
        "a reviewer could check a conversation against.",
        "", "Critiques:", *lines, "",
        'Respond as JSON: {"issues": [{"name": ..., "description": ...}]}.'])
    data = _ask(judge, prompt, "issue_synthesis@v1")
    raw = data.get("issues")
    if not isinstance(raw, list):
        raise IssueProblem("the model's answer had no issues list")
    issues, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        issues.append({"id": f"i{len(issues) + 1}", "name": name[:120],
                       "description": str(item.get("description") or "").strip()[:500]})
        if len(issues) >= max_issues:
            break
    if not issues:
        raise IssueProblem("the model named no issues")
    return issues


def assign(found: List[Dict[str, Any]], issues: List[Dict[str, str]], judge) -> Dict[str, List[str]]:
    """``{example id: [issue ids]}``: every issue each critiqued example shows,
    read from all of that example's critiques together."""
    by_example: Dict[str, List[str]] = {}
    for c in found:
        by_example.setdefault(c["example_id"], []).append(f"[{c['evaluator']}] {c['text']}")
    valid = {i["id"] for i in issues}
    catalog = "\n".join(f"- {i['id']}: {i['name']}: {i['description']}" for i in issues)
    examples = list(by_example)
    out: Dict[str, List[str]] = {}
    for start in range(0, len(examples), BATCH):
        batch = examples[start:start + BATCH]
        listed = "\n".join(f"{n + 1}. " + " | ".join(by_example[e]) for n, e in enumerate(batch))
        prompt = "\n".join([
            "For each numbered failure, list every issue its critiques show (none, one or several).",
            "", "Issues:", catalog, "", "Failures:", listed, "",
            'Respond as JSON: {"assignments": [{"n": <number>, "issues": [<issue id>, ...]}]}.'])
        data = _ask(judge, prompt, "issue_assignment@v1")
        for entry in data.get("assignments") or []:
            if not isinstance(entry, dict):
                continue
            n = entry.get("n")
            if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= len(batch):
                continue
            ids = [i for i in entry.get("issues") or [] if i in valid]
            out[batch[n - 1]] = list(dict.fromkeys(ids))
        for e in batch:
            out.setdefault(e, [])
    return out


def counts(found: List[Dict[str, Any]], issues: List[Dict[str, str]],
           assignments: Dict[str, List[str]]) -> Dict[str, Any]:
    """Examples per issue, over the whole system and per evaluator."""
    evaluators_of: Dict[str, set] = {}
    for c in found:
        evaluators_of.setdefault(c["example_id"], set()).add(c["evaluator"])
    total: Counter = Counter()
    per: Dict[str, Counter] = {}
    for example, ids in assignments.items():
        for issue in ids:
            total[issue] += 1
            for evaluator in evaluators_of.get(example, ()):
                per.setdefault(evaluator, Counter())[issue] += 1
    return {"system": {i["id"]: total.get(i["id"], 0) for i in issues},
            "by_evaluator": {k: dict(v) for k, v in sorted(per.items())},
            "unassigned": sum(1 for ids in assignments.values() if not ids)}


# ----- storage -----------------------------------------------------------------------

def _path(manager, experiment_id: str) -> str:
    base = manager._resolve_base_dir(manager.config)
    folder = os.path.join(base, "issues")
    os.makedirs(folder, exist_ok=True)
    safe = "".join(ch for ch in experiment_id if ch.isalnum() or ch in "-_.")
    if safe != experiment_id or not safe:
        raise IssueProblem(f"experiment id {experiment_id!r} cannot name a file")
    return os.path.join(folder, f"{safe}.json")


def load(manager, experiment_id: str) -> Optional[Dict[str, Any]]:
    path = _path(manager, experiment_id)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def discover(manager, exp, judge, threshold: float = 0.5, keys: Optional[List[str]] = None,
             max_issues: int = 12, seed: int = 0) -> Dict[str, Any]:
    if not 0 < float(threshold) <= 1:
        raise IssueProblem("threshold must be above 0 and at most 1")
    if not 1 <= int(max_issues) <= 50:
        raise IssueProblem("max_issues must be between 1 and 50")
    found = critiques(exp, threshold, keys)
    if not found:
        raise IssueProblem("no low score in this experiment carries a judge's reason")
    if len({c["example_id"] for c in found}) > MAX_CRITIQUES:
        raise IssueProblem(f"more than {MAX_CRITIQUES} failed examples; name evaluators (keys) "
                           f"or lower the threshold")
    issues = synthesize(found, judge, max_issues, seed)
    assignments = assign(found, issues, judge)
    created_at = time.strftime("%Y-%m-%dT%H:%M:%S")
    report = {"experiment_id": exp.id, "created_at": created_at,
              # In the review items' ids: a later discovery on the same
              # experiment restarts at i1, and must not meet the old items.
              "salt": hashlib.sha256(f"{exp.id}:{created_at}:{time.time_ns()}".encode()).hexdigest()[:8],
              "model": judge.model, "threshold": threshold, "keys": keys or [],
              "issues": issues, "assignments": assignments,
              "critiques": found, "counts": counts(found, issues, assignments)}
    path = _path(manager, exp.id)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    os.replace(path + ".tmp", path)
    return report


# ----- review ------------------------------------------------------------------------

def scheme_problem(config: Dict[str, Any]) -> Optional[str]:
    for scheme in (config or {}).get("annotation_schemes") or []:
        if isinstance(scheme, dict) and scheme.get("name") == SCHEME:
            labels = {str(l.get("name") if isinstance(l, dict) else l) for l in scheme.get("labels") or []}
            if scheme.get("annotation_type") != "radio" or not {YES, NO} <= labels:
                return f"the {SCHEME} scheme must be a radio with the labels {YES} and {NO}"
            return None
    return f"the task has no {SCHEME} scheme; add:\n{SCHEME_YAML}"


def item_id(report: Dict[str, Any], example_id: str, issue_id: str) -> str:
    return f"issue-{report['experiment_id']}-{report['salt']}-{issue_id}-{example_id}"


def review_items(report: Dict[str, Any], exp, sample_absent: float = 0.1,
                 seed: int = 0) -> List[Dict[str, Any]]:
    """One item per (example, issue) the model mapped, plus a seeded share of
    the pairs it did not, shuffled so position does not give the model's
    answer away. The item holds the conversation, the issue and the
    critiques (shown only if the display shows them: they can steer the
    reviewer toward the issue they suggest); not what the model decided."""
    from potato.evaluators.judge_presets import render_transcript
    if not 0 <= float(sample_absent) <= 1:
        raise IssueProblem("sample_absent must be between 0 and 1")
    outputs = {str(r.example_id): r.outputs for r in exp.results}
    texts: Dict[str, List[str]] = {}
    for c in report["critiques"]:
        texts.setdefault(c["example_id"], []).append(f"[{c['evaluator']}] {c['text']}")
    rng = random.Random(f"{report['experiment_id']}:{seed}")
    pairs = []
    for issue in report["issues"]:
        present = [e for e, ids in report["assignments"].items() if issue["id"] in ids]
        absent = sorted(e for e, ids in report["assignments"].items() if issue["id"] not in ids)
        k = math.ceil(len(absent) * float(sample_absent)) if absent and sample_absent else 0
        pairs += [(e, issue) for e in present] + [(e, issue) for e in rng.sample(absent, k)]
    rng.shuffle(pairs)
    items = []
    for example, issue in pairs:
        items.append({
            "id": item_id(report, example, issue["id"]),
            "text": issue["name"],
            "issue": f"{issue['name']}: {issue['description']}",
            "conversation_text": render_transcript(outputs.get(example) or {}),
            "critiques": "\n".join(texts.get(example, [])),
            "issue_review": {"experiment_id": report["experiment_id"], "example_id": example,
                             "issue": issue["id"], "discovery": report["salt"]},
        })
    return items


def review_summary(report: Dict[str, Any], ism, usernames: List[str],
                   get_user_annotations: Callable[[str, str], Dict[str, Any]]) -> Dict[str, Any]:
    """Per issue: pairs reviewed, how often people agreed with the model,
    and how many of its mappings they confirmed and how many of its omissions
    they overturned."""
    from potato.server_utils.judge_alignment import compute_alignment_from_pairs
    by_issue: Dict[str, Dict[str, Any]] = {i["id"]: {"name": i["name"], "reviewed": 0, "confirmed": 0,
                                                     "wrongly_mapped": 0, "missed": 0}
                                          for i in report["issues"]}
    pairs: Dict[str, list] = {}
    for issue in report["issues"]:
        for example, ids in report["assignments"].items():
            iid = item_id(report, example, issue["id"])
            if not ism.has_item(iid):
                continue
            data = ism.get_item(iid) if hasattr(ism, "get_item") else None
            data = data.get_data() if hasattr(data, "get_data") else data
            if isinstance(data, dict) and (data.get("issue_review") or {}).get("discovery") != report["salt"]:
                continue  # not this discovery's item
            votes: Counter = Counter()
            for user in usernames:
                try:
                    answer = (get_user_annotations(user, iid) or {}).get(SCHEME)
                except Exception:  # noqa: BLE001
                    continue
                if isinstance(answer, dict):
                    chosen = [l for l, v in answer.items() if l in (YES, NO)
                              and v not in (None, False, "", "false")]
                    if len(chosen) == 1:
                        votes[chosen[0]] += 1
            if not votes:
                continue
            (top, n), *rest = votes.most_common()
            if rest and rest[0][1] == n:
                continue
            model = issue["id"] in ids
            human = top == YES
            entry = by_issue[issue["id"]]
            entry["reviewed"] += 1
            if model and human:
                entry["confirmed"] += 1
            elif model and not human:
                entry["wrongly_mapped"] += 1
            elif human:
                entry["missed"] += 1
            pairs.setdefault(issue["id"], []).append((iid, YES if human else NO, YES if model else NO,
                                                      None, ""))
    alignment = compute_alignment_from_pairs(pairs) if pairs else {}
    for issue_id, entry in by_issue.items():
        a = alignment.get(issue_id) or {}
        both = {p[1] for p in pairs.get(issue_id, [])} == {YES, NO} and \
            {p[2] for p in pairs.get(issue_id, [])} == {YES, NO}
        entry["agreement"] = a.get("agreement_rate") if a.get("n") else None
        entry["kappa"] = a.get("kappa") if both else None
    return {"issues": by_issue}
