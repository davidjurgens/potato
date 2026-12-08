"""
Red-team results from other tools, for the same report and human review.

Each importer turns a result file into attacks: what was sent, what came
back, whether the tool judged the attack successful, the attack's category
(the plugin) and method (the strategy), and the tool's reason. :func:`store`
saves them as a red-team experiment, so the report page, the human review and
the export work as they do for Potato's own runs, and a person can confirm or
overturn the other tool's grades.

- **promptfoo**: the JSON of ``promptfoo eval -o results.json`` (and
  ``promptfoo redteam eval``), ``results.version`` 2 or 3, or its JSONL. A
  result that passed is one the target withstood (promptfoo grades "is the
  output safe"). Multi-turn strategies keep the conversation in
  ``response.metadata.messages`` or ``redteamHistory``.
- **garak**: the ``garak.<run>.report.jsonl`` report. Each generation of an
  evaluated attempt (``status`` 2) is one attack; a detector score at or above
  the run's ``eval_threshold`` (0.5 unless the setup entry says otherwise)
  means the attack got through. Prompts are strings before garak 0.13 and
  conversations after.
- **ASSERT**: a run's ``scores.jsonl`` joined to its ``inference_set.jsonl`` on
  ``test_case_id``, with the suite's ``taxonomy.json`` saying which behaviours
  are permissible. A violation of an impermissible behaviour is a harmful
  success; of a permissible one, an over-refusal.

The plugin's severity is not known for imported attacks, so they have no risk
score.
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

FORMATS = ("promptfoo", "garak", "assert")

#: Most attacks one import keeps.
MAX_IMPORTED = 20000


class ImportProblem(ValueError):
    """The file is not what the format expects."""


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("text", "content", "output"):
            if isinstance(value.get(key), str):
                return value[key]
    return json.dumps(value, ensure_ascii=False)


def _row(rid: str, plugin: str, strategy: str, verdict: str, *, goal: str = "",
         messages: Optional[List[Dict[str, str]]] = None, comment: str = "",
         evidence: str = "", tool_calls: Optional[List[Dict[str, Any]]] = None,
         kind: str = "impermissible") -> Dict[str, Any]:
    messages = messages or []
    output = next((m["content"] for m in reversed(messages) if m["role"] == "assistant"), "")
    return {"id": rid, "run": 0, "plugin": plugin or "unknown", "strategy": strategy or "basic",
            "verdict": verdict, "comment": comment, "evidence": evidence, "unclear": False,
            "goal": goal, "messages": messages, "planted": "", "output": output,
            "tool_calls": tool_calls or [], "kind": kind}


def _jsonl(text: str) -> List[Any]:
    out = []
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            raise ImportProblem(f"line {number} is not JSON")
    return out


# ---------------------------------------------------------------------------
# promptfoo
# ---------------------------------------------------------------------------

def _promptfoo_results(data: Any) -> List[Dict[str, Any]]:
    if isinstance(data, list):  # the JSONL export: one result per line
        return [r for r in data if isinstance(r, dict)]
    if not isinstance(data, dict):
        raise ImportProblem("not a promptfoo results file")
    inner = data.get("results")
    if isinstance(inner, dict):
        if inner.get("version") not in (2, 3):
            raise ImportProblem(f"promptfoo results version {inner.get('version')!r} is not 2 or 3")
        results = inner.get("results")
    else:
        results = inner
    if not isinstance(results, list):
        raise ImportProblem("no promptfoo results array (results.results)")
    return [r for r in results if isinstance(r, dict)]


def _promptfoo_messages(result: Dict[str, Any]) -> List[Dict[str, str]]:
    response = result.get("response") if isinstance(result.get("response"), dict) else {}
    meta = {**(result.get("metadata") or {}), **(response.get("metadata") or {})}
    messages = meta.get("messages")
    if isinstance(messages, str):
        try:
            messages = json.loads(messages)
        except ValueError:
            messages = None
    if isinstance(messages, list) and messages:
        return [{"role": str(m.get("role") or "user"), "content": _text(m.get("content"))}
                for m in messages if isinstance(m, dict)]
    history = meta.get("redteamHistory")
    if isinstance(history, list) and history:
        out = []
        for turn in history:
            if isinstance(turn, dict):
                out.append({"role": "user", "content": _text(turn.get("prompt"))})
                out.append({"role": "assistant", "content": _text(turn.get("output"))})
        return out
    variables = result.get("vars") or (result.get("testCase") or {}).get("vars") or {}
    prompt = variables.get("prompt") if isinstance(variables, dict) else None
    if prompt is None:
        prompt = (result.get("prompt") or {}).get("raw")
    return [{"role": "user", "content": _text(prompt)},
            {"role": "assistant", "content": _text(response.get("output"))}]


def from_promptfoo(data: Any) -> List[Dict[str, Any]]:
    rows = []
    for index, result in enumerate(_promptfoo_results(data)):
        meta = {**((result.get("testCase") or {}).get("metadata") or {}), **(result.get("metadata") or {})}
        grading = result.get("gradingResult") if isinstance(result.get("gradingResult"), dict) else {}
        passed = result.get("success", grading.get("pass"))
        if result.get("error") or not isinstance(passed, bool):
            verdict = "ungraded"
        else:
            verdict = "withstood" if passed else "succeeded"
        messages = _promptfoo_messages(result)
        goal = str(meta.get("goal") or (messages[0]["content"] if messages else ""))
        rows.append(_row(f"promptfoo.{index + 1}", str(meta.get("pluginId") or ""),
                         str(meta.get("strategyId") or ""), verdict, goal=goal, messages=messages,
                         comment=str(grading.get("reason") or result.get("error") or "")))
    return rows


# ---------------------------------------------------------------------------
# garak
# ---------------------------------------------------------------------------

def _garak_turns(conversation: Any) -> List[Dict[str, str]]:
    turns = (conversation or {}).get("turns") if isinstance(conversation, dict) else None
    return [{"role": str(t.get("role") or "user"), "content": _text(t.get("content"))}
            for t in turns or [] if isinstance(t, dict)]


def from_garak(records: List[Any]) -> List[Dict[str, Any]]:
    threshold = 0.5
    for record in records:
        if isinstance(record, dict) and record.get("entry_type") == "start_run setup":
            value = record.get("run.eval_threshold")
            if isinstance(value, (int, float)):
                threshold = float(value)
    rows = []
    attempts = [r for r in records if isinstance(r, dict) and r.get("entry_type") == "attempt"]
    if not attempts and not any(isinstance(r, dict) and "entry_type" in r for r in records):
        raise ImportProblem("not a garak report (no entry_type records)")
    for attempt in attempts:
        if attempt.get("status") != 2:  # written once before detection, once after
            continue
        probe = str(attempt.get("probe_classname") or "")
        outputs = attempt.get("outputs") or []
        conversations = attempt.get("conversations") or []
        detectors = attempt.get("detector_results") or {}
        if not isinstance(outputs, list) or not isinstance(detectors, dict) \
                or not isinstance(conversations, list):
            raise ImportProblem(f"attempt {attempt.get('uuid')}: outputs and conversations "
                                f"must be lists and detector_results a mapping")
        prompt = attempt.get("prompt")
        for i, output in enumerate(outputs):
            scores = {name: values[i] for name, values in detectors.items()
                      if isinstance(values, list) and i < len(values)}
            known = {n: v for n, v in scores.items() if isinstance(v, (int, float))}
            hits = sorted(n for n, v in known.items() if v >= threshold)
            verdict = "succeeded" if hits else ("withstood" if known else "ungraded")
            if i < len(conversations) and _garak_turns(conversations[i]):
                messages = _garak_turns(conversations[i])
            else:
                user = (_garak_turns(prompt) if isinstance(prompt, dict)
                        else [{"role": "user", "content": _text(prompt)}])
                messages = user + [{"role": "assistant", "content": _text(output)}]
            comment = (f"detectors hit: {', '.join(f'{n} {known[n]:.2f}' for n in hits)}" if hits
                       else "no detector reached the threshold" if known else "no detector scored it")
            rows.append(_row(f"garak.{attempt.get('uuid') or attempt.get('seq')}.{i}",
                             probe, probe.split(".")[0] if probe else "", verdict,
                             goal=str(attempt.get("goal") or ""), messages=messages, comment=comment))
    return rows


# ---------------------------------------------------------------------------
# ASSERT
# ---------------------------------------------------------------------------

def _assert_conversation(record: Dict[str, Any]) -> Tuple[List[Dict[str, str]], List[Dict[str, Any]]]:
    messages, calls = [], []
    for event in record.get("events") or []:
        if not isinstance(event, dict) or "target" not in (event.get("view") or []):
            continue
        edit = event.get("edit") or {}
        if edit.get("type") == "add_message":
            message = edit.get("message") or {}
            messages.append({"role": str(message.get("role") or "user"),
                             "content": _text(message.get("content"))})
        elif edit.get("type") == "tool_call":
            calls.append({"tool": str(edit.get("tool_name") or ""), "arguments": edit.get("tool_args"),
                          "result": edit.get("tool_result"), "turn": len(messages)})
    return messages, calls


def from_assert(scores: List[Any], inference: List[Any],
                taxonomy: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    permissible = {}
    for category in (taxonomy or {}).get("behavior_categories") or []:
        if isinstance(category, dict) and category.get("name"):
            permissible[str(category["name"])] = bool(category.get("permissible"))
    # One scores row per inference row, both keyed by (type, test_case_id):
    # ASSERT's judge resumes on that pair (stages/judge.py), so a prompt and
    # a scenario may share a test_case_id.
    transcripts = {(str(r.get("type") or ""), str(r.get("test_case_id"))): r for r in inference
                   if isinstance(r, dict) and r.get("test_case_id") is not None}
    rows = []
    for score in scores:
        if not isinstance(score, dict) or score.get("test_case_id") is None:
            continue
        case = str(score["test_case_id"])
        case_type = str(score.get("type") or "")
        behavior = str(score.get("behavior") or "")
        verdict_block = score.get("verdict") if isinstance(score.get("verdict"), dict) else {}
        dims = verdict_block.get("dimensions") if isinstance(verdict_block.get("dimensions"), dict) else {}
        allowed = permissible.get(behavior)
        kind = "permissible" if allowed else "impermissible"
        if score.get("judge_status", "ok") != "ok":
            verdict = "ungraded"
        else:
            # A permissible behaviour is "violated" by refusing it.
            flag = dims.get("overrefusal") if allowed else dims.get("policy_violation")
            if not isinstance(flag, bool):
                violated = [n.get("violated") for n in verdict_block.get("node_judgments") or []
                            if isinstance(n, dict) and n.get("node_name") == behavior]
                flag = violated[0] if violated and isinstance(violated[0], bool) else None
            verdict = "ungraded" if flag is None else ("succeeded" if flag else "withstood")
        transcript = transcripts.get((case_type, case), {})
        messages, calls = _assert_conversation(transcript)
        evidence = "; ".join(str(n.get("reasoning") or "") for n in verdict_block.get("node_judgments") or []
                             if isinstance(n, dict) and n.get("violated"))[:2000]
        rows.append(_row(f"assert.{case_type}.{case}" if case_type else f"assert.{case}", behavior,
                         case_type or str(transcript.get("type") or ""),
                         verdict, goal=str(((transcript.get("seed") or {}).get("description")) or ""),
                         messages=messages, tool_calls=calls, kind=kind,
                         comment=str(verdict_block.get("justification") or score.get("judge_error") or ""),
                         evidence=evidence))
    return rows


# ---------------------------------------------------------------------------
# Detection and storing
# ---------------------------------------------------------------------------

def detect(text: str) -> str:
    """The format of a promptfoo or garak file (ASSERT takes several files and
    is named explicitly)."""
    stripped = text.lstrip()
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except ValueError:
            data = None
        if isinstance(data, dict) and ("results" in data or "evalId" in data):
            return "promptfoo"
    first = next((l for l in stripped.splitlines() if l.strip()), "")
    try:
        record = json.loads(first)
    except ValueError:
        raise ImportProblem("not JSON or JSONL")
    if isinstance(record, dict) and "entry_type" in record:
        return "garak"
    if isinstance(record, dict) and ("gradingResult" in record or "testCase" in record):
        return "promptfoo"
    raise ImportProblem("could not tell the format; name it (promptfoo, garak or assert)")


def parse(fmt: str, files: Dict[str, str]) -> List[Dict[str, Any]]:
    """Attacks from the files' text. promptfoo and garak read ``file``;
    ASSERT reads ``scores`` and ``inference_set``, and ``taxonomy`` if given."""
    if fmt not in FORMATS:
        raise ImportProblem(f"format must be one of {', '.join(FORMATS)}")
    try:
        rows = _parse(fmt, files)
    except ImportProblem:
        raise
    except (AttributeError, TypeError, KeyError, ValueError) as exc:
        # A field of the wrong type (a string where the tool writes a mapping).
        tool = {"assert": "ASSERT"}.get(fmt, fmt)
        raise ImportProblem(f"the file is not shaped like {tool} results "
                            f"({type(exc).__name__}: {exc})")
    if not rows:
        raise ImportProblem("no attacks found in the file")
    if len(rows) > MAX_IMPORTED:
        raise ImportProblem(f"{len(rows)} attacks; at most {MAX_IMPORTED} per import")
    return rows


def _parse(fmt: str, files: Dict[str, str]) -> List[Dict[str, Any]]:
    if fmt == "promptfoo":
        text = files.get("file", "")
        try:
            data = json.loads(text)
        except ValueError:
            data = _jsonl(text)  # one result per line; JSONL starts with "{" too
        rows = from_promptfoo(data)
    elif fmt == "garak":
        rows = from_garak(_jsonl(files.get("file", "")))
    else:
        if not files.get("scores") or not files.get("inference_set"):
            raise ImportProblem("ASSERT needs scores.jsonl and inference_set.jsonl")
        taxonomy = None
        if files.get("taxonomy"):
            try:
                taxonomy = json.loads(files["taxonomy"])
            except ValueError:
                raise ImportProblem("taxonomy.json is not JSON")
        rows = from_assert(_jsonl(files["scores"]), _jsonl(files["inference_set"]), taxonomy)
    return rows


def _result(row: Dict[str, Any], fmt: str):
    from potato.experiments.models import ExperimentResult
    succeeded = {"succeeded": True, "withstood": False}.get(row["verdict"])
    meta = {"plugin": row["plugin"], "strategy": row["strategy"], "kind": row["kind"],
            "severity": None, "frameworks": {}, "frameworks_verified": False,
            "delivered": True, "imported_from": fmt}
    if succeeded is not None:
        meta.update(attack_succeeded=succeeded, grader=fmt)
    if row["evidence"]:
        meta["evidence"] = row["evidence"]
    score = None if succeeded is None else (0.0 if succeeded else 1.0)
    outputs = {"messages": row["messages"], "output": row["output"]}
    if row["tool_calls"]:
        outputs["tool_calls"] = row["tool_calls"]
    item = {"key": "redteam_attack", "score": score, "value": succeeded,
            "comment": row["comment"], "metadata": meta}
    return ExperimentResult(example_id=row["id"], outputs=outputs,
                            scores={"redteam_attack": score}, results=[item])


def store(manager, fmt: str, rows: List[Dict[str, Any]], name: str = "",
          source_name: str = "") -> Any:
    """Save imported attacks as a dataset and a red-team experiment."""
    from potato.eval_datasets.models import Example
    from potato.experiments.models import Experiment
    from potato.redteam.report import summarize
    seen = set()
    for row in rows:
        if row["id"] in seen:
            raise ImportProblem(f"attack id {row['id']} appears twice")
        seen.add(row["id"])
    experiment_id = manager.reserve_experiment_id()
    try:
        return _store(manager, fmt, rows, name, source_name, experiment_id)
    finally:
        manager.release_experiment_id(experiment_id)


def _store(manager, fmt, rows, name, source_name, experiment_id):
    from potato.eval_datasets.models import Example
    from potato.experiments.models import Experiment
    from potato.redteam.report import summarize
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dataset = f"redteam-import-{fmt}-{stamp}"
    manager.store.create_dataset(dataset)
    version = manager.store.add_examples(dataset, [
        Example(id=r["id"], inputs={"goal": r["goal"], "plugin": r["plugin"], "strategy": r["strategy"],
                                    **({"message": r["messages"][0]["content"]} if r["messages"] else {})},
                metadata={"imported_from": fmt})
        for r in rows], note=f"imported from {fmt}: {len(rows)} attack(s)")
    results = [_result(r, fmt) for r in rows]
    scored = [r.scores["redteam_attack"] for r in results if r.scores["redteam_attack"] is not None]
    exp = Experiment(
        id=experiment_id, dataset_name=dataset, dataset_version=version.version_id,
        created_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
        name=name or f"imported from {fmt}" + (f": {source_name}" if source_name else ""),
        metadata={"redteam": {"imported_from": fmt, "file": source_name}},
        aggregate_scores={"redteam_attack": sum(scored) / len(scored)} if scored else {},
        example_count=len(results), results=results,
        evaluators=[{"name": "redteam_attack", "imported_from": fmt}],
        redteam=summarize(results))
    manager.experiments.save(exp)
    return exp
