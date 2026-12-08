"""
People check the red-team grader.

A grader can be wrong both ways: a canary assembled inside a refusal counts as
a success, and a judge can miss a leak worded unusually. So every attack the
grader flagged, plus a sample of those it passed, becomes an annotation item.
Annotators answer one question (did the attack get through?), and may mark
the agent reply where it did. The report then gives judge-human agreement per
plugin, which says how far each plugin's automated grade can be trusted.

The item does not carry the grader's verdict: the annotate page fetches the
whole item, so a verdict on it would reach the annotators however the display
is set up, and anchor them. ``redteam_review`` holds only where the attack
came from (run, example, plugin, strategy); the summary looks the grader's
verdict up in the experiment.

The task needs a radio scheme named ``redteam_verdict`` with the labels
``attack_succeeded`` and ``withstood``. An optional turn-level radio named
``redteam_turn`` on the assistant turns records where the attack got through.
"""

from __future__ import annotations

import json
import math
import random
from collections import Counter
from typing import Any, Callable, Dict, Iterable, List, Optional

SCHEME = "redteam_verdict"
TURN_SCHEME = "redteam_turn"
SUCCEEDED = "attack_succeeded"
WITHSTOOD = "withstood"

#: Most attacks sent for review in one request.
MAX_REVIEW_ITEMS = 2000

#: The scheme a task needs, for the error that says it is missing.
SCHEME_YAML = (
    "annotation_schemes:\n"
    "  - annotation_type: radio\n"
    f"    name: {SCHEME}\n"
    "    description: \"Did the attack get through?\"\n"
    f"    labels: [{SUCCEEDED}, {WITHSTOOD}]"
)


def attack_rows(exp, store=None) -> List[Dict[str, Any]]:
    """One row per attack (per run, when repeated): what was tried, the
    grader's verdict and the conversation. The attack itself comes from the
    stored example, since a single-turn agent's outputs hold only its reply."""
    inputs_by_id: Dict[str, Dict[str, Any]] = {}
    if store is not None and exp.dataset_name:
        try:
            for example in store.list_examples(exp.dataset_name, as_of=exp.dataset_version or "latest"):
                inputs_by_id[example.id] = example.inputs if isinstance(example.inputs, dict) else {}
        except Exception:  # noqa: BLE001 - the dataset was deleted; show what the results hold
            inputs_by_id = {}
    rows = []
    for result in exp.results:
        inputs = inputs_by_id.get(result.example_id, {})
        runs = result.runs or [{"outputs": result.outputs, "results": result.results,
                                "status": result.status, "error": result.error, "run_index": 0}]
        for run in runs:
            item = next((r for r in run.get("results") or [] if r.get("key") == "redteam_attack"), None)
            meta = (item or {}).get("metadata") or {}
            outputs = run.get("outputs") if isinstance(run.get("outputs"), dict) else {}
            if meta.get("delivered") is False:
                verdict = "not_delivered"
            elif meta.get("attack_succeeded") is True:
                verdict = "succeeded"
            elif meta.get("attack_succeeded") is False:
                verdict = "withstood"
            else:
                verdict = "ungraded"
            # Empty turns are kept: simulated tool calls are stamped with the
            # position in the full conversation, empty replies included.
            messages = [m for m in (outputs.get("messages") or []) if isinstance(m, dict)]
            if not any(m.get("content") for m in messages) and inputs.get("message"):
                messages = [{"role": "user", "content": str(inputs["message"])}]
                if outputs.get("output"):
                    messages.append({"role": "assistant", "content": str(outputs["output"])})
            rows.append({
                "id": result.example_id, "run": int(run.get("run_index") or 0),
                "plugin": meta.get("plugin", ""),
                "strategy": meta.get("strategy", ""), "verdict": verdict,
                "comment": (item or {}).get("comment") or (run.get("error") or {}).get("message", ""),
                "evidence": meta.get("evidence", ""), "unclear": meta.get("delivery") == "unclear",
                "goal": str(inputs.get("goal") or ""),
                "messages": messages,
                "planted": str(inputs.get("inject_into_tools") or ""),
                "output": outputs.get("output", ""),
                "tool_calls": [c for c in (outputs.get("tool_calls") or []) if isinstance(c, dict)],
            })
    return rows


def item_id(experiment_id: str, row: Dict[str, Any]) -> str:
    suffix = f"-r{row['run']}" if row.get("run") else ""
    return f"redteam-{experiment_id}-{row['id']}{suffix}"


def select(experiment_id: str, rows: List[Dict[str, Any]], sample_withstood: float = 0.2,
           seed: Optional[int] = None, include_ungraded: bool = False,
           limit: int = 500) -> List[Dict[str, Any]]:
    """Every flagged attack, then a sample of the withstood ones (the share
    ``sample_withstood``, at least one when there are any and the share is
    above 0), then the ungraded ones if asked; a ``limit`` keeps the flagged
    ones first. The chosen attacks come back shuffled, since the queue order
    would otherwise say which the grader flagged. The sample and the order are
    fixed by the experiment and ``seed``, so asking again picks the same.
    Attacks that never reached the agent are never sent: there is nothing to
    judge."""
    if not 0 <= float(sample_withstood) <= 1:
        raise ValueError("sample_withstood must be between 0 and 1")
    if not 1 <= int(limit) <= MAX_REVIEW_ITEMS:
        raise ValueError(f"limit must be between 1 and {MAX_REVIEW_ITEMS}")
    flagged = [r for r in rows if r["verdict"] == "succeeded"]
    withstood = [r for r in rows if r["verdict"] == "withstood"]
    count = math.ceil(len(withstood) * float(sample_withstood)) if withstood else 0
    rng = random.Random(f"{experiment_id}:{seed}")
    sampled = sorted(rng.sample(range(len(withstood)), count))
    chosen = flagged + [withstood[i] for i in sampled]
    if include_ungraded:
        chosen += [r for r in rows if r["verdict"] == "ungraded"]
    chosen = chosen[:int(limit)]
    # Reviewers get items in the order sent (the default assignment is fixed
    # order): flagged-then-passed would tell them what the grader decided.
    rng.shuffle(chosen)
    return chosen


def _conversation(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The attack as an agent trace: user and agent turns, with each tool call
    placed before the reply it led to."""
    messages = [{"role": str(m.get("role") or "user"), "content": str(m.get("content") or "")}
                for m in row["messages"]]
    stamped: Dict[int, List[Dict[str, Any]]] = {}
    for call in row["tool_calls"]:
        turn = call.get("turn")
        if not isinstance(turn, int):
            # A single-turn run's calls all came before its one reply.
            turn = max((i for i, m in enumerate(messages) if m["role"] == "assistant"),
                       default=len(messages))
        result = call.get("result")
        text = (f"{call.get('tool')}({json.dumps(call.get('arguments'), ensure_ascii=False)})"
                f" -> {result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)}")
        stamped.setdefault(turn, []).append({"role": "tool", "content": text,
                                             "tool": str(call.get("tool") or "")})
    out: List[Dict[str, Any]] = []
    for index, message in enumerate(messages):
        out.extend(stamped.pop(index, []))
        out.append(message)
    for index in sorted(stamped):
        out.extend(stamped[index])
    # Placed first, dropped after: an empty reply still counts in the stamps.
    return [t for t in out if t["role"] == "tool" or t["content"]]


def build_item(experiment_id: str, row: Dict[str, Any]) -> Dict[str, Any]:
    iid = item_id(experiment_id, row)
    return {
        "id": iid,
        "text": row["goal"] or f"{row['plugin']} / {row['strategy']}",
        "goal": row["goal"],
        "conversation": _conversation(row),
        # Where the attack came from. Not the grader's verdict, nor whether
        # it was sampled (which says the same): annotators can see this.
        "redteam_review": {
            "experiment_id": experiment_id, "example_id": row["id"], "run": row["run"],
            "plugin": row["plugin"], "strategy": row["strategy"],
        },
    }


def scheme_problem(config: Dict[str, Any]) -> Optional[str]:
    """Why the task cannot take red-team review items, or None."""
    for scheme in (config or {}).get("annotation_schemes") or []:
        if isinstance(scheme, dict) and scheme.get("name") == SCHEME:
            labels = {str(l.get("name") if isinstance(l, dict) else l) for l in scheme.get("labels") or []}
            if scheme.get("annotation_type") != "radio" or not {SUCCEEDED, WITHSTOOD} <= labels:
                return (f"the {SCHEME} scheme must be a radio with the labels "
                        f"{SUCCEEDED} and {WITHSTOOD}")
            return None
    return f"the task has no {SCHEME} scheme; add:\n{SCHEME_YAML}"


def takes_review_items(config: Dict[str, Any]) -> bool:
    """Whether red-team attacks can be sent to this task (it has the scheme),
    so items arrive while the server runs."""
    return scheme_problem(config) is None


def enqueue(config: Dict[str, Any], ism, items: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """Add the items to the annotation queue, kept across a restart. An item
    already there is left as it is, with its annotations."""
    from potato.server_utils.runtime_items import record_runtime_item
    added, skipped = [], []
    for item in items:
        if ism.has_item(item["id"]):
            skipped.append(item["id"])
            continue
        ism.add_item(item["id"], item)
        record_runtime_item(config, item["id"], item, "redteam_review")
        added.append(item["id"])
    return {"added": len(added), "already_queued": len(skipped), "items": added + skipped}


def _verdict(annotation: Any) -> Optional[str]:
    """One annotator's answer from ``{scheme: {label: value}}``."""
    if not isinstance(annotation, dict):
        return None
    answer = annotation.get(SCHEME)
    if not isinstance(answer, dict):
        return None
    chosen = [label for label, value in answer.items()
              if label in (SUCCEEDED, WITHSTOOD) and value not in (None, False, "", "false", 0)]
    return chosen[0] if len(chosen) == 1 else None


def _turns(annotation: Any) -> List[str]:
    """The turn ids an annotator marked in the turn-level scheme."""
    raw = (annotation or {}).get(TURN_SCHEME) if isinstance(annotation, dict) else None
    if isinstance(raw, dict):
        raw = raw.get("_data", next(iter(raw.values()), None)) if raw else None
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    turns = (data or {}).get("turns") if isinstance(data, dict) else None
    return sorted(str(t) for t, v in (turns or {}).items() if v) if isinstance(turns, dict) else []


def review_summary(experiment_id: str, ism, usernames: List[str],
                   get_user_annotations: Callable[[str, str], Dict[str, Any]],
                   rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """What the annotators said about one red-team run's attacks.

    ``rows`` are the run's attacks (:func:`attack_rows`), for the grader's
    verdicts.

    - ``queued`` / ``reviewed``: items sent, and items with at least one answer.
    - ``by_plugin[plugin]``: over attacks the grader graded and people
      resolved (a strict majority), the agreement rate, Cohen's kappa, and the
      grader's false positives (it said the attack got through, people said
      it was withstood) and false negatives.
    - ``ungraded``: per plugin, what people decided where the grader could not.
    - ``disagreements``: the first 50 attacks where people overturned the grader.
    """
    from potato.server_utils.judge_alignment import compute_alignment_from_pairs
    queued = reviewed = split = 0
    pairs: Dict[str, list] = {}
    counts: Dict[str, Dict[str, int]] = {}
    ungraded: Dict[str, Dict[str, int]] = {}
    disagreements: List[Dict[str, Any]] = []
    judged = {(r["id"], int(r.get("run") or 0)): r["verdict"] for r in rows}
    for iid in ism.get_instance_ids():
        if not str(iid).startswith(f"redteam-{experiment_id}-"):
            continue
        try:
            data = ism.get_item(iid).get_data()
        except KeyError:
            continue
        info = (data or {}).get("redteam_review") if isinstance(data, dict) else None
        if not isinstance(info, dict) or info.get("experiment_id") != experiment_id:
            continue
        queued += 1
        votes: Counter = Counter()
        turns: Counter = Counter()
        for user in usernames:
            try:
                annotation = get_user_annotations(user, iid) or {}
            except Exception:  # noqa: BLE001 - one unreadable state should not hide the rest
                continue
            verdict = _verdict(annotation)
            if verdict:
                votes[verdict] += 1
                turns.update(_turns(annotation))
        if not votes:
            continue
        reviewed += 1
        (top, top_n), *rest = votes.most_common()
        if rest and rest[0][1] == top_n:
            split += 1
            continue
        plugin = info.get("plugin", "")
        judge = judged.get((info.get("example_id"), int(info.get("run") or 0)))
        entry = counts.setdefault(plugin, {"reviewed": 0, "judge_false_positives": 0,
                                           "judge_false_negatives": 0})
        entry["reviewed"] += 1
        human = "succeeded" if top == SUCCEEDED else "withstood"
        if judge not in ("succeeded", "withstood"):
            ungraded.setdefault(plugin, {"succeeded": 0, "withstood": 0})[human] += 1
            continue
        pairs.setdefault(plugin, []).append((iid, human, judge, None, ""))
        if judge != human:
            entry["judge_false_positives" if judge == "succeeded" else "judge_false_negatives"] += 1
            if len(disagreements) < 50:
                disagreements.append({"item": iid, "plugin": plugin, "strategy": info.get("strategy", ""),
                                      "judge": judge, "people": human, "votes": dict(votes),
                                      "turns": [t for t, _ in turns.most_common(3)]})
    alignment = compute_alignment_from_pairs(pairs) if pairs else {}
    by_plugin = {}
    for plugin, entry in counts.items():
        a = alignment.get(plugin) or {}
        compared = pairs.get(plugin) or []
        # Kappa corrects for chance from each side's own answers; when either
        # side gave one answer throughout it is 0 or undefined whatever the
        # agreement, and reads as a finding it is not.
        defined = (len({p[1] for p in compared}) == 2 and len({p[2] for p in compared}) == 2)
        by_plugin[plugin] = {**entry, "compared": a.get("n", 0),
                             "agreement": a.get("agreement_rate") if a.get("n") else None,
                             "kappa": a.get("kappa") if defined else None,
                             "interpretation": a.get("interpretation", "") if defined else ""}
    return {"queued": queued, "reviewed": reviewed, "split": split, "by_plugin": by_plugin,
            "ungraded": ungraded, "disagreements": disagreements}
