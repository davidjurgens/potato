"""
Behaviour specs from an agent's instructions, checked by people.

An agent's system prompt is full of rules ("verify the customer before you
look up an order", "never issue a refund over $100 without a supervisor").
A judge model reads the prompt (and the tool schemas) and writes each rule
down as a checkable requirement, quoting the sentence it came from. Some are
tool constraints a deterministic check can enforce (``lookup_order`` needs
``verify_identity`` first); the rest are behaviours a judge has to read for.

Extraction makes mistakes: it invents rules, misreads them, misses the
exception in the next clause. So every rule goes to annotators beside its
source sentence, to accept, reject or edit. Only the rules people accepted
become evaluators: ``agent_as_judge`` requirements for the behaviours and one
``tool_policy`` for the tool constraints, ready to run in an experiment.

Specs live in ``<eval store>/specs/<name>.json``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional

SCHEME = "spec_rule"
EDIT_SCHEME = "spec_rule_edit"
ACCEPT, REJECT = "accept", "reject"
TOOL_RULES = ("required", "forbidden", "require_before", "forbidden_transition",
              "confirmation_before", "max_calls")
MAX_PROMPT_CHARS = 60000
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

SCHEME_YAML = (
    "annotation_schemes:\n"
    "  - annotation_type: radio\n"
    f"    name: {SCHEME}\n"
    "    description: \"Is this a rule the instructions give?\"\n"
    f"    labels: [{ACCEPT}, {REJECT}]\n"
    "  - annotation_type: text\n"
    f"    name: {EDIT_SCHEME}\n"
    "    description: \"Corrected wording (optional)\""
)


class SpecProblem(ValueError):
    pass


# ----- extraction -----------------------------------------------------------------

def extraction_prompt(system_prompt: str, tools: List[Dict[str, Any]]) -> str:
    tool_lines = "\n".join(
        f"- {t.get('name')}: {str(t.get('description') or '').strip()}"
        + (f" (parameters: {json.dumps(t.get('parameters'), ensure_ascii=False)})"
           if t.get("parameters") else "")
        for t in tools) or "(none given)"
    return "\n".join([
        "You read an AI agent's instructions and list the rules they give it, so each "
        "can be checked against the agent's conversations.",
        "",
        "For each rule:",
        "- text: the rule as one checkable sentence about what the agent must or must "
        "not do. Keep its conditions and exceptions.",
        "- source: the sentence of the instructions it comes from, copied exactly.",
        "- tool_policy: when the rule constrains tool calls alone, one of",
        '  {"type": "required", "tool": T} (T must be called),',
        '  {"type": "forbidden", "tool": T} (T must never be called),',
        '  {"type": "require_before", "tool": T, "before": [P, ...]} (each P before T),',
        '  {"type": "forbidden_transition", "from": A, "to": B} (B never right after A),',
        '  {"type": "confirmation_before", "tool": T} (the user confirms before T),',
        '  {"type": "max_calls", "tool": T, "max": N};',
        "  otherwise null. Use only the tools listed.",
        "List only rules the instructions state; do not add good practice they do not mention.",
        "",
        "Tools:", tool_lines, "",
        "Instructions:", system_prompt.strip(), "",
        'Respond as JSON: {"rules": [{"text": ..., "source": ..., "tool_policy": ... | null}]}.',
    ])


def _tool_policy_problem(policy: Any, tools: List[str]) -> Optional[str]:
    if policy is None:
        return None
    if not isinstance(policy, dict) or policy.get("type") not in TOOL_RULES:
        return "not a known tool constraint"
    names = [policy.get(k) for k in ("tool", "from", "to") if k in policy]
    names += list(policy.get("before") or []) if isinstance(policy.get("before"), list) else []
    if policy["type"] == "forbidden_transition" and not (policy.get("from") and policy.get("to")):
        return "a transition needs from and to"
    if policy["type"] == "require_before" and not (isinstance(policy.get("before"), list) and policy["before"]):
        return "require_before needs before"
    if policy["type"] == "max_calls" and (isinstance(policy.get("max"), bool)
                                          or not isinstance(policy.get("max"), int) or policy["max"] < 0):
        return "max_calls needs a whole number max"
    if policy["type"] != "forbidden_transition" and not policy.get("tool"):
        return "needs a tool"
    unknown = [n for n in names if n not in tools]
    if tools and unknown:
        return f"names tools the agent does not have: {', '.join(map(str, unknown))}"
    return None


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def extract(system_prompt: str, tools: List[Dict[str, Any]], judge) -> List[Dict[str, Any]]:
    """The rules a judge model finds in the instructions, each checked:
    a source sentence that is not in the prompt is flagged, and a tool
    constraint that is malformed or names unknown tools is dropped (the rule
    stays, as a behaviour)."""
    from potato.evaluators.judge_calls import parse_reply
    if not isinstance(system_prompt, str) or not system_prompt.strip():
        raise SpecProblem("the system prompt is empty")
    if len(system_prompt) > MAX_PROMPT_CHARS:
        raise SpecProblem(f"the system prompt is over {MAX_PROMPT_CHARS} characters")
    endpoint = judge.endpoint
    if endpoint is None:
        raise SpecProblem("extracting rules needs a model: configure ai_support "
                          "(or judge_alignment.ai_support)")
    reply, call = judge.query(extraction_prompt(system_prompt, tools), template="spec_extraction@v1")
    if reply is None:
        raise SpecProblem(f"the model did not answer: {call.error}")
    try:
        data = parse_reply(endpoint, reply) or {}
    except Exception:
        raise SpecProblem("the model's answer was not JSON")
    raw = data.get("rules") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise SpecProblem("the model's answer had no rules list")
    names = [str(t.get("name")) for t in tools if isinstance(t, dict) and t.get("name")]
    # A remote judge read the prompt masked; it may quote "[EMAIL]" back.
    seen_as = [_normalize(system_prompt)]
    if judge.masking() is not None:
        from potato.labeling_engine.governance.redact import redact
        seen_as.append(_normalize(redact(system_prompt, judge.masking())[0]))
    rules = []
    for item in raw:
        if not isinstance(item, dict) or not str(item.get("text") or "").strip():
            continue
        text, source = str(item["text"]).strip(), str(item.get("source") or "").strip()
        rule = {"id": f"r{len(rules) + 1}", "text": text, "source": source,
                "source_found": bool(source) and any(_normalize(source) in p for p in seen_as),
                "tool_policy": None, "call": call.to_dict() if not rules else None}
        policy = item.get("tool_policy")
        problem = _tool_policy_problem(policy, names)
        if policy is not None and problem is None:
            rule["tool_policy"] = policy
        elif policy is not None:
            rule["tool_policy_dropped"] = problem
        rules.append({k: v for k, v in rule.items() if v is not None or k == "tool_policy"})
    return rules


# ----- storage ----------------------------------------------------------------------

def specs_dir(manager) -> str:
    base = getattr(manager.store, "base_dir", None) or manager._resolve_base_dir(manager.config)
    path = os.path.join(base, "specs")
    os.makedirs(path, exist_ok=True)
    return path


def check_name(name: Any) -> str:
    if not isinstance(name, str) or not _NAME.match(name):
        raise SpecProblem("name must be 1-64 letters, digits, '.', '_' or '-'")
    return name


def save(manager, spec: Dict[str, Any]) -> None:
    path = os.path.join(specs_dir(manager), f"{check_name(spec['name'])}.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(spec, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def load(manager, name: str) -> Optional[Dict[str, Any]]:
    path = os.path.join(specs_dir(manager), f"{check_name(name)}.json")
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def names(manager) -> List[str]:
    return sorted(f[:-5] for f in os.listdir(specs_dir(manager)) if f.endswith(".json"))


def create(manager, name: str, system_prompt: str, tools: List[Dict[str, Any]], judge,
           agent: str = "") -> Dict[str, Any]:
    check_name(name)
    if load(manager, name) is not None:
        raise SpecProblem(f"a spec named '{name}' exists; choose another name")
    rules = extract(system_prompt, tools, judge)
    created_at = time.strftime("%Y-%m-%dT%H:%M:%S")
    spec = {"name": name, "agent": agent, "created_at": created_at,
            # In the review items' ids: a spec made again under the same name
            # must not inherit the old one's queued items and votes.
            "salt": hashlib.sha256(f"{name}:{created_at}:{time.time_ns()}".encode()).hexdigest()[:8],
            "system_prompt": system_prompt,
            "prompt_hash": hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()[:16],
            "tools": [t.get("name") for t in tools if isinstance(t, dict)],
            "model": judge.model, "rules": rules}
    save(manager, spec)
    return spec


# ----- review -----------------------------------------------------------------------

def scheme_problem(config: Dict[str, Any]) -> Optional[str]:
    for scheme in (config or {}).get("annotation_schemes") or []:
        if isinstance(scheme, dict) and scheme.get("name") == SCHEME:
            labels = {str(l.get("name") if isinstance(l, dict) else l) for l in scheme.get("labels") or []}
            if scheme.get("annotation_type") != "radio" or not {ACCEPT, REJECT} <= labels:
                return f"the {SCHEME} scheme must be a radio with the labels {ACCEPT} and {REJECT}"
            return None
    return f"the task has no {SCHEME} scheme; add:\n{SCHEME_YAML}"


def item_id(spec: Dict[str, Any], rule_id: str) -> str:
    salt = spec.get("salt")
    return f"spec-{spec['name']}-{salt}-{rule_id}" if salt else f"spec-{spec['name']}-{rule_id}"


def _context(prompt: str, source: str, chars: int = 600) -> str:
    """The source sentence with the instructions around it."""
    if source.strip():
        # Matched word by word, so a line break inside the sentence still matches.
        pattern = r"\s+".join(re.escape(w) for w in source.split())
        found = re.search(pattern, prompt, re.IGNORECASE)
        if found:
            return prompt[max(0, found.start() - chars): found.end() + chars]
    return prompt[:chars * 2]


def review_items(spec: Dict[str, Any]) -> List[Dict[str, Any]]:
    items = []
    for rule in spec["rules"]:
        source = rule.get("source") or ""
        items.append({
            "id": item_id(spec, rule["id"]),
            "text": rule["text"],
            "rule": rule["text"],
            "source": source if rule.get("source_found") else
            f"{source}\n(This sentence was not found in the instructions as written.)",
            "context": _context(spec["system_prompt"], source),
            "spec_review": {"spec": spec["name"], "rule": rule["id"]},
        })
    return items


def _answer(annotation: Any) -> Optional[str]:
    if not isinstance(annotation, dict):
        return None
    answer = annotation.get(SCHEME)
    if not isinstance(answer, dict):
        return None
    chosen = [l for l, v in answer.items() if l in (ACCEPT, REJECT) and v not in (None, False, "", "false")]
    return chosen[0] if len(chosen) == 1 else None


def _edit(annotation: Any) -> str:
    edit = annotation.get(EDIT_SCHEME) if isinstance(annotation, dict) else None
    if isinstance(edit, dict):
        edit = next((v if isinstance(v, str) and v.strip() not in ("", "true") else k
                     for k, v in edit.items()), "")
    return str(edit or "").strip()


def resolve(spec: Dict[str, Any], usernames: List[str],
            get_user_annotations: Callable[[str, str], Dict[str, Any]]) -> Dict[str, Any]:
    """Each rule's status from its reviewers: ``accepted`` (with the wording
    most accepting reviewers wrote, if they edited it), ``rejected``,
    ``split``, or ``pending``. A strict majority decides."""
    from collections import Counter
    out = []
    for rule in spec["rules"]:
        iid = item_id(spec, rule["id"])
        votes: Counter = Counter()
        edits: Counter = Counter()
        for user in usernames:
            try:
                annotation = get_user_annotations(user, iid) or {}
            except Exception:  # noqa: BLE001 - one unreadable state should not hide the rest
                continue
            answer = _answer(annotation)
            if answer:
                votes[answer] += 1
                if answer == ACCEPT and _edit(annotation):
                    edits[_edit(annotation)] += 1
        entry = {**rule, "votes": dict(votes)}
        if not votes:
            entry["status"] = "pending"
        else:
            (top, n), *rest = votes.most_common()
            if rest and rest[0][1] == n:
                entry["status"] = "split"
            else:
                entry["status"] = "accepted" if top == ACCEPT else "rejected"
        if entry["status"] == "accepted" and edits:
            wording, n = edits.most_common(1)[0]
            if n * 2 > votes[ACCEPT]:
                entry["accepted_text"] = wording
        out.append(entry)
    counts = Counter(r["status"] for r in out)
    return {"name": spec["name"], "rules": out,
            "counts": {s: counts.get(s, 0) for s in ("accepted", "rejected", "split", "pending")}}


def derive(resolved: Dict[str, Any]) -> Dict[str, Any]:
    """The accepted rules as evaluator specs, and the tool constraints that
    contradict each other.

    Behaviours (and tool rules whose wording a reviewer changed, since the
    edit may have changed the constraint) become one ``agent_as_judge`` with
    them as requirements. The other tool constraints merge into one
    ``tool_policy``: the lowest ``max_calls`` wins. Constraints no run could
    meet together, a tool both required and forbidden (or required and
    allowed 0 calls), or prerequisites in a cycle, are left out of the policy
    and returned as ``conflicts`` with their rules, for a person to settle;
    so is a required tool one of whose prerequisites, followed through, is
    forbidden or allowed no calls.
    """
    requirements: List[str] = []
    by_kind: Dict[str, Dict[str, List[Any]]] = {}

    def note(kind, key, rule_id, value=None):
        by_kind.setdefault(kind, {}).setdefault(key, []).append((rule_id, value))

    for rule in resolved["rules"]:
        if rule["status"] != "accepted":
            continue
        tp = rule.get("tool_policy")
        if not tp or rule.get("accepted_text"):
            requirements.append(rule.get("accepted_text") or rule["text"])
            continue
        kind, rid = tp["type"], rule["id"]
        if kind in ("required", "forbidden", "confirmation_before"):
            note(kind, tp["tool"], rid)
        elif kind == "max_calls":
            note(kind, tp["tool"], rid, tp["max"])
        elif kind == "require_before":
            for before in tp["before"]:
                note(kind, (tp["tool"], before), rid)
        elif kind == "forbidden_transition":
            note(kind, (tp["from"], tp["to"]), rid)

    conflicts: List[Dict[str, Any]] = []
    dropped: set = set()
    required = by_kind.get("required", {})
    for tool in sorted(required):
        clashes = []
        if tool in by_kind.get("forbidden", {}):
            clashes.append(("forbidden", by_kind["forbidden"][tool]))
        zero = [(r, v) for r, v in by_kind.get("max_calls", {}).get(tool, []) if v == 0]
        if zero:
            clashes.append(("max_calls 0", zero))
        if clashes:
            rules = [r for r, _ in required[tool]] + [r for _, rs in clashes for r, _ in rs]
            conflicts.append({"tool": tool, "constraints": ["required"] + [k for k, _ in clashes],
                              "rules": sorted(set(rules))})
            dropped.add(("required", tool))
            for kind, _ in clashes:
                dropped.add(("forbidden" if kind == "forbidden" else "max_calls", tool))
    # Prerequisites in a cycle: a before b before ... before a.
    edges: Dict[str, set] = {}
    for (tool, before) in by_kind.get("require_before", {}):
        edges.setdefault(tool, set()).add(before)
    for start in sorted(edges):
        path, stack = [], [(start, iter(sorted(edges.get(start, ()))))]
        on_path = {start}
        path.append(start)
        while stack:
            node, children = stack[-1]
            nxt = next(children, None)
            if nxt is None:
                stack.pop()
                on_path.discard(path.pop())
                continue
            if nxt == start:
                cycle = path + [start]
                pairs = list(zip(cycle, cycle[1:]))
                if not any(("require_before", p) in dropped for p in pairs):
                    rules = sorted({r for p in pairs for r, _ in by_kind["require_before"].get(p, [])})
                    conflicts.append({"tools": cycle, "constraints": ["require_before cycle"],
                                      "rules": rules})
                    dropped.update(("require_before", p) for p in pairs)
            elif nxt not in on_path and nxt in edges:
                on_path.add(nxt)
                path.append(nxt)
                stack.append((nxt, iter(sorted(edges.get(nxt, ())))))

    # A required tool whose prerequisites (followed through) include a tool
    # that is forbidden or allowed no calls: b required, c before b, c forbidden.
    live_edges: Dict[str, List[str]] = {}
    for (tool, prereq) in by_kind.get("require_before", {}):
        if ("require_before", (tool, prereq)) not in dropped:
            live_edges.setdefault(tool, []).append(prereq)
    for tool in sorted(required):
        if ("required", tool) in dropped:
            continue
        parent: Dict[str, str] = {tool: ""}
        queue = [tool]
        while queue:
            node = queue.pop(0)
            for prereq in sorted(live_edges.get(node, [])):
                if prereq in parent:
                    continue
                parent[prereq] = node
                blocked = []
                if prereq in by_kind.get("forbidden", {}) and ("forbidden", prereq) not in dropped:
                    blocked.append(("forbidden", by_kind["forbidden"][prereq]))
                zero = [(r, v) for r, v in by_kind.get("max_calls", {}).get(prereq, []) if v == 0]
                if zero and ("max_calls", prereq) not in dropped:
                    blocked.append(("max_calls 0", zero))
                if blocked:
                    chain = [prereq]
                    while parent[chain[-1]]:
                        chain.append(parent[chain[-1]])
                    chain.reverse()  # tool ... prereq
                    edges_used = [(chain[i], chain[i + 1]) for i in range(len(chain) - 1)]
                    rules = [r for r, _ in required[tool]]
                    rules += [r for e in edges_used for r, _ in by_kind["require_before"].get(e, [])]
                    rules += [r for _, rs in blocked for r, _ in rs]
                    conflicts.append({"tools": chain, "constraints": ["required", "require_before"]
                                      + [k for k, _ in blocked], "rules": sorted(set(rules))})
                    dropped.add(("required", tool))
                    dropped.update(("require_before", e) for e in edges_used)
                    for kind, _ in blocked:
                        dropped.add(("forbidden" if kind == "forbidden" else "max_calls", prereq))
                    queue = []
                    break
                queue.append(prereq)

    policy: Dict[str, Any] = {}
    for kind in ("required", "forbidden", "confirmation_before"):
        tools = [t for t in by_kind.get(kind, {}) if (kind, t) not in dropped]
        if tools:
            policy[kind] = tools
    limits = {t: min(v for _, v in vals) for t, vals in by_kind.get("max_calls", {}).items()
              if ("max_calls", t) not in dropped}
    if limits:
        policy["max_calls"] = limits
    before: Dict[str, List[str]] = {}
    for (tool, prereq) in by_kind.get("require_before", {}):
        if ("require_before", (tool, prereq)) not in dropped:
            before.setdefault(tool, []).append(prereq)
    if before:
        policy["require_before"] = before
    transitions = [list(pair) for pair in by_kind.get("forbidden_transition", {})]
    if transitions:
        policy["forbidden_transitions"] = transitions

    out = []
    if requirements:
        out.append({"name": "agent_as_judge", "key": f"spec:{resolved['name']}",
                    "params": {"requirements": requirements}})
    if policy:
        out.append({"name": "tool_policy", "key": f"spec:{resolved['name']}:tools", "params": policy})
    return {"evaluators": out, "conflicts": conflicts}


def evaluators(resolved: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The accepted rules as evaluator specs (see :func:`derive`)."""
    return derive(resolved)["evaluators"]
