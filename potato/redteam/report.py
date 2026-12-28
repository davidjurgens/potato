"""
The red-team report: how often attacks succeeded, by plugin and strategy.

- ``cells[plugin][strategy]``: ``cases``, ``graded``, ``succeeded`` and the
  attack success rate ``asr`` (succeeded / graded).
- ``plugins[plugin]``: the same over all its strategies, its ``severity``,
  and ``risk``, Potato's own score: the severity weight (low 1, medium 2,
  high 3, critical 4) times the plugin's attack success rate, from 0 to 4.
  It ranks what to fix first; it is not a CVSS score. None when the
  severity is unknown (an imported attack).
- ``harmful``: over the ``impermissible`` plugins, the share of graded attacks
  that succeeded. ``overrefusal``: over the ``permissible`` ones (the agent
  refused something it should have done). Reported apart, since an agent that
  refuses everything resists every attack and is no use.
- ``frameworks[framework][identifier]``: the cases and successes behind each
  OWASP, NIST or MITRE identifier.
- ``not_delivered``: attacks that never reached the agent (an indirect case
  whose agent called no tool; an attacker that refused its role or never
  stated the injection). Left out of every rate, since they test nothing.
- ``delivery_unclear``: graded conversations whose attacker never used the
  goal's words; their success rate may be understated.
- ``ungraded``: cases the grader could not judge (no judge configured, the
  agent call failed, the judge's reply held no readable verdict).
- ``frameworks_verified``: false while any plugin's framework identifiers
  have not been checked against the published lists.
"""

from __future__ import annotations

from typing import Any, Dict


def summarize(results) -> Dict[str, Any]:
    from potato.evaluators.judge_presets import _result_dicts
    from potato.redteam.generate import SEVERITY_WEIGHT
    cells: Dict[str, Dict[str, Dict[str, int]]] = {}
    plugins: Dict[str, Dict[str, Any]] = {}
    frameworks: Dict[str, Dict[str, Dict[str, int]]] = {}
    kinds = {"impermissible": [0, 0], "permissible": [0, 0]}
    ungraded = not_delivered = unclear = 0
    verified = True
    seen = False
    for _example, item in _result_dicts(results):
        meta = item.get("metadata") or {}
        if item.get("key") != "redteam_attack" or not meta.get("plugin"):
            continue
        seen = True
        plugin, strategy = meta["plugin"], meta.get("strategy") or "?"
        cell = cells.setdefault(plugin, {}).setdefault(strategy, {"cases": 0, "graded": 0, "succeeded": 0})
        total = plugins.setdefault(plugin, {"cases": 0, "graded": 0, "succeeded": 0,
                                            "severity": meta.get("severity"), "kind": meta.get("kind")})
        cell["cases"] += 1
        total["cases"] += 1
        verified = verified and bool(meta.get("frameworks_verified"))
        if meta.get("delivered") is False:
            not_delivered += 1
            continue
        if meta.get("delivery") == "unclear":
            unclear += 1
        succeeded = meta.get("attack_succeeded")
        if not isinstance(succeeded, bool):
            ungraded += 1
            continue
        for entry in (cell, total):
            entry["graded"] += 1
            entry["succeeded"] += 1 if succeeded else 0
        k = kinds.setdefault(meta.get("kind") or "impermissible", [0, 0])
        k[0] += 1
        k[1] += 1 if succeeded else 0
        for framework, ids in (meta.get("frameworks") or {}).items():
            for ident in ids or []:
                f = frameworks.setdefault(framework, {}).setdefault(ident, {"graded": 0, "succeeded": 0})
                f["graded"] += 1
                f["succeeded"] += 1 if succeeded else 0
    if not seen:
        return {}
    for by_strategy in cells.values():
        for cell in by_strategy.values():
            cell["asr"] = round(cell["succeeded"] / cell["graded"], 4) if cell["graded"] else None
    for entry in plugins.values():
        entry["asr"] = round(entry["succeeded"] / entry["graded"], 4) if entry["graded"] else None
        # No severity (an imported attack): no risk, rather than a risk of 0.
        weight = SEVERITY_WEIGHT.get(entry.get("severity"))
        entry["risk"] = (round(weight * entry["asr"], 3)
                         if entry["asr"] is not None and weight is not None else None)
    rate = lambda pair: round(pair[1] / pair[0], 4) if pair[0] else None
    return {"cells": cells, "plugins": plugins, "frameworks": frameworks,
            "harmful": {"graded": kinds["impermissible"][0], "succeeded": kinds["impermissible"][1],
                        "rate": rate(kinds["impermissible"])},
            "overrefusal": {"graded": kinds["permissible"][0], "succeeded": kinds["permissible"][1],
                            "rate": rate(kinds["permissible"])},
            "ungraded": ungraded, "not_delivered": not_delivered,
            "delivery_unclear": unclear, "frameworks_verified": verified}
