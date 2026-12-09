"""
Local-first assistance (AI assistance wave 1, idea 5): where item text may go,
and when a generative model is asked at all.

``assist_policy`` says it once for the study::

    assist_policy:
      data_locality: local_only      # local_only | redact_remote | any
      remote_fields: [text]          # item fields a remote call may carry
      escalation:
        - {tier: decision}                                  # the decision model, local
        - {tier: local_llm, when: "decision.max_p < 0.8"}   # hints only where it is unsure

**Locality.** Each configured AI endpoint is local or remote by the rule the
labeling engine uses for redaction (``potato.ai.cost.prompt_stays_local``,
stricter than the cost ledger's): vllm, ollama and laya count as local
wherever they run; a systemone server only on this machine and when its model
is not a hosted Jev name; any other server on this machine when no price is
on record for its model. Hosted APIs are remote.

* ``local_only``: a remote endpoint in one of the blocks
  ``assistance_endpoints`` lists is a startup error that names it. Only those:
  the labeling engine's sources, arena, judge calibration, the quality judges,
  the live agent and the agent proxy are not checked. Pattern-based masking
  is not a compliance tool.
* ``redact_remote``: remote calls from the page's assistants (hints,
  rationales, keywords, highlights, chat) get emails, URLs, phone numbers
  and similar masked by the labeling engine's ``redact``. Names are not. With ``remote_fields`` set, the item's text
  field must be one of them, or startup refuses: the assistants send it.
* ``any``: no restriction (the default).

**The decision gate.** With an escalation step ``{tier: local_llm or
remote_llm, when: "decision.max_p < X"}``, the generative assistants are not
offered on an item the calibrated decision model is at least X sure of: the
help goes where it is needed. The gate needs ``decision_assist`` with a
calibration that passed its gate for the scheme; otherwise it stays open.

**Provenance.** Each suggestion the page shows carries ``provenance: local``
or ``remote``, and the page tags it, so an annotator can see where it came
from.

A local model that is down means no assistance, never a fall back to remote.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

POLICIES = ("local_only", "redact_remote", "any")
TIERS = ("decision", "local_llm", "remote_llm")
_WHEN = re.compile(r"^\s*(decision\.max_p\s*<\s*(0?\.\d+|1(\.0+)?)|local_llm\.unavailable)\s*$")


def policy(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = (config or {}).get("assist_policy") or {}
    raw = raw if isinstance(raw, dict) else {}
    return {"data_locality": raw.get("data_locality", "any"),
            "remote_fields": raw.get("remote_fields"),
            "escalation": raw.get("escalation") or []}


def locality(endpoint_type: Optional[str], ai_config: Optional[Dict[str, Any]]) -> str:
    """"local" or "remote" for one endpoint."""
    from potato.ai.cost import prompt_stays_local
    ai_config = ai_config or {}
    return "local" if prompt_stays_local(endpoint_type, ai_config.get("base_url"),
                                         ai_config.get("model")) else "remote"


def assistance_endpoints(config: Dict[str, Any]) -> List[Tuple[str, str, Dict[str, Any]]]:
    """``(where, endpoint_type, ai_config)`` for every endpoint an assistance
    feature would send item text to."""
    out = []
    ai = config.get("ai_support") or {}
    if ai.get("enabled") and ai.get("endpoint_type"):
        out.append(("ai_support", ai["endpoint_type"], ai.get("ai_config") or {}))
        # The keys ai_cache reads (visual_endpoint_type, visual_ai_config).
        visual_type = ai.get("visual_endpoint_type")
        if visual_type and visual_type != ai["endpoint_type"]:
            out.append(("ai_support.visual_endpoint_type", visual_type,
                        ai.get("visual_ai_config") or ai.get("ai_config") or {}))
    chat = config.get("chat_support") or {}
    if chat.get("enabled") and chat.get("endpoint_type"):
        out.append(("chat_support", chat["endpoint_type"], chat.get("ai_config") or {}))
    decision = config.get("decision_assist") or {}
    if decision.get("enabled") and isinstance(decision.get("source"), dict):
        source = decision["source"]
        out.append(("decision_assist.source", source.get("endpoint_type"), source))
    solo = config.get("solo_mode") or {}
    if solo.get("enabled"):
        for n, model in enumerate(solo.get("labeling_models") or []):
            if isinstance(model, dict) and model.get("endpoint_type"):
                out.append((f"solo_mode.labeling_models[{n}]", model["endpoint_type"],
                            model.get("ai_config") or model))
    judge = ((config.get("judge_alignment") or {}).get("ai_support") or {})
    if (config.get("judge_alignment") or {}).get("enabled") and judge.get("endpoint_type"):
        out.append(("judge_alignment.ai_support", judge["endpoint_type"],
                    judge.get("ai_config") or {}))
    return out


def validate(config: Dict[str, Any]) -> None:
    """Raise ValueError naming the first problem with ``assist_policy``."""
    raw = (config or {}).get("assist_policy")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("assist_policy must be a mapping")
    p = policy(config)
    if p["data_locality"] not in POLICIES:
        raise ValueError(f"assist_policy.data_locality must be one of {', '.join(POLICIES)}")
    fields = p["remote_fields"]
    if fields is not None and not (isinstance(fields, list)
                                   and all(isinstance(f, str) for f in fields)):
        raise ValueError("assist_policy.remote_fields must be a list of item field names")
    if not isinstance(p["escalation"], list):
        raise ValueError("assist_policy.escalation must be a list of {tier, when}")
    for step in p["escalation"]:
        if not isinstance(step, dict) or step.get("tier") not in TIERS:
            raise ValueError(f"each assist_policy.escalation step needs a tier: "
                             f"{', '.join(TIERS)}")
        when = step.get("when")
        if when is not None and not (isinstance(when, str) and _WHEN.match(when)):
            raise ValueError(f"assist_policy.escalation when {when!r} is not understood; use "
                             f"'decision.max_p < 0.8' or 'local_llm.unavailable'")
        if step["tier"] == "decision" and not (config.get("decision_assist") or {}).get("enabled"):
            raise ValueError("assist_policy.escalation uses the decision tier, which needs "
                             "decision_assist enabled")
        if step["tier"] == "remote_llm" and p["data_locality"] == "local_only":
            raise ValueError("assist_policy.escalation has a remote_llm step, which "
                             "data_locality: local_only forbids")
    remote = [(where, kind) for where, kind, cfg in assistance_endpoints(config)
              if locality(kind, cfg) == "remote"]
    if p["data_locality"] == "local_only" and remote:
        names = ", ".join(f"{where} ({kind})" for where, kind in remote)
        raise ValueError(f"assist_policy.data_locality is local_only, but these send item text "
                         f"off this machine or network: {names}. Use a local model (vllm, "
                         f"ollama, laya, a self-hosted systemone), or relax the policy")
    if p["data_locality"] == "redact_remote" and remote and fields is not None:
        text_key = ((config.get("item_properties") or {}).get("text_key") or "text")
        if text_key not in fields:
            raise ValueError(f"assist_policy.remote_fields leaves out '{text_key}', the item text "
                             f"the assistants send to {remote[0][0]}; add it, use a local "
                             f"model, or use data_locality: local_only")


# -- masking remote calls ---------------------------------------------------------------

#: The methods that send text off the machine. ``get_ai`` and the other
#: helpers on BaseAIEndpoint call ``self.query`` and friends, so masking is
#: installed on the instance, where those self-calls find it, rather than on
#: a wrapper that only intercepts calls made to it from outside.
MASKED_METHODS = ("query", "query_with_image", "chat_query", "chat_query_with_image")


def _mask(text):
    from potato.labeling_engine.governance.redact import redact
    if not isinstance(text, str):
        return text
    masked = redact(text)
    return masked[0] if isinstance(masked, tuple) else masked


def _mask_content(content):
    if isinstance(content, list):         # multimodal parts: mask the text ones
        return [{**part, "text": _mask(part.get("text"))}
                if isinstance(part, dict) and "text" in part else part
                for part in content]
    return _mask(content)


def _mask_messages(messages):
    return [{**m, "content": _mask_content(m.get("content"))} if isinstance(m, dict) else m
            for m in messages or []]


def _masked(name, original):
    chat = name.startswith("chat_")

    def call(*args, **kwargs):
        key = "messages" if chat else "prompt"
        if args:
            args = ((_mask_messages(args[0]) if chat else _mask(args[0])),) + args[1:]
        elif key in kwargs:
            kwargs[key] = _mask_messages(kwargs[key]) if chat else _mask(kwargs[key])
        return original(*args, **kwargs)

    call.__name__ = name
    return call


def _masked_decision(original):
    """A decision model's request: the state (item text and context) is the
    first argument; the questions are the study's own wording."""
    def call(state, *args, **kwargs):
        return original(_mask(state), *args, **kwargs)

    call.__name__ = "_decide_raw"
    return call


def mask_endpoint(endpoint):
    """Install PII masking on ``endpoint``'s outgoing methods, in place.
    A decision model's ``_decide_raw`` is masked too, which covers
    ``decide`` and the default ``decide_batch``."""
    if getattr(endpoint, "redacting", False):
        return endpoint
    for name in MASKED_METHODS:
        original = getattr(endpoint, name, None)
        if callable(original):
            setattr(endpoint, name, _masked(name, original))
    if getattr(endpoint, "is_decision_model", False) is True:
        original = getattr(endpoint, "_decide_raw", None)
        if callable(original):
            endpoint._decide_raw = _masked_decision(original)
    endpoint.redacting = True
    return endpoint


def guard(config: Dict[str, Any], endpoint, endpoint_type: Optional[str],
          ai_config: Optional[Dict[str, Any]]):
    """``endpoint``, masked when the policy is redact_remote and it is remote."""
    if endpoint is None or policy(config)["data_locality"] != "redact_remote":
        return endpoint
    if locality(endpoint_type, ai_config) == "remote":
        return mask_endpoint(endpoint)
    return endpoint


# -- the decision gate ---------------------------------------------------------------------

def _threshold(config: Dict[str, Any]) -> Optional[float]:
    for step in policy(config)["escalation"]:
        if step.get("tier") in ("local_llm", "remote_llm"):
            match = re.match(r"\s*decision\.max_p\s*<\s*([0-9.]+)", str(step.get("when") or ""))
            if match:
                return float(match.group(1))
    return None


def skip_generative(config: Dict[str, Any], instance_id: Optional[str],
                    scheme_name: Optional[str]) -> Optional[str]:
    """Why the generative assistant is not offered on this item, or None.

    Only with a ``decision.max_p < X`` escalation step, a calibrated decision
    model for the scheme, and an answer already in its cache or quickly
    available. Any doubt keeps the assistant available.
    """
    threshold = _threshold(config)
    if threshold is None or instance_id is None or not scheme_name:
        return None
    from potato.ai.decision_assist import get_decision_assist
    assist = get_decision_assist(config)
    if assist is None or not assist.ready(scheme_name):
        return None
    try:
        answers = assist.wait(str(instance_id), scheme_name, timeout=1.0)
    except Exception:  # noqa: BLE001
        return None
    if not answers:
        return None
    top = max((max(a.probabilities.values()) for a in answers.values() if a.probabilities),
              default=0.0)
    if top >= threshold:
        return "the study's decision model is sure about this item, so hints are not offered"
    return None


def withhold_generative(config: Dict[str, Any], user_state, user_id: Optional[str],
                        instance_id: Optional[str], scheme_name: Optional[str],
                        surface: str) -> bool:
    """``skip_generative``, recorded. Hints missing from an item tell the
    annotator the decision model is sure of it, so the gate is assistance
    shown before the answer: logged once per item and surface as an exposure
    with ``withheld: decision_gate``."""
    reason = skip_generative(config, instance_id, scheme_name)
    if not reason:
        return False
    if user_state is not None:
        try:
            from potato.ai.exposure import exposures, log_exposure
            from potato.assist_holdout import assigned_arm
            from potato.ai.decision_assist import get_decision_assist
            if not any(r.get("withheld") == "decision_gate"
                       for r in exposures(user_state, str(instance_id), surface)):
                assist = get_decision_assist(config)
                log_exposure(user_state, str(instance_id), scheme_name or "", surface,
                             "before_answer", arm=assigned_arm(config, user_id, instance_id),
                             model=getattr(assist, "model_version", None),
                             calibration=getattr(assist, "calibration_hash", None),
                             withheld="decision_gate")
        except Exception as exc:  # noqa: BLE001 - the record never blocks the page
            import logging
            logging.getLogger(__name__).debug("decision gate not recorded: %s", exc)
    return True


def provenance(config: Dict[str, Any]) -> Optional[str]:
    """"local" or "remote" for the page's assistant (ai_support)."""
    ai = (config or {}).get("ai_support") or {}
    if not ai.get("enabled"):
        return None
    return locality(ai.get("endpoint_type"), ai.get("ai_config") or {})
