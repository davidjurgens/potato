"""
AI code suggestions for a passage, from the project codebook.

The coder asks for suggestions on the item in front of them. The configured
AI endpoint (``ai_support``) is given the codebook (each code with its short
definition) and the item's text, and proposes codes with the exact passage
each applies to and a reason. Nothing is written until the coder accepts a
suggestion; an accepted one is saved as the coder's own span, through the
same save as the annotation page.

The model's quote is located in the text on the server, so a suggestion's
offsets index the text span offsets index; a quote that does not occur in
the text is dropped, as is a code that is not in the codebook and a passage
the coder has already coded with that code.

QDA Mode, a codebook-backed span scheme, and ``ai_support`` are required.
The endpoint goes through the AI manager, so the project's assist policy
(``assist_policy``, redaction of remote prompts) applies as for the other
assistants.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from .segments import _ItemText

logger = logging.getLogger(__name__)

MAX_SUGGESTIONS = 8
MAX_TEXT_CHARS = 12000


class SuggestError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _span_codebook_scheme(config: dict) -> Optional[dict]:
    for scheme in config.get("annotation_schemes") or []:
        if isinstance(scheme, dict) and scheme.get("annotation_type") == "span" \
                and scheme.get("codebook"):
            return scheme
    return None


def _endpoint():
    try:
        from potato.ai.ai_cache import get_ai_cache_manager
        manager = get_ai_cache_manager()
    except Exception:  # noqa: BLE001
        manager = None
    return getattr(manager, "ai_endpoint", None) if manager is not None else None


COOLDOWN_SECONDS = 5.0
_last_request: Dict[str, float] = {}


def _cooldown(username: str) -> None:
    """One request per coder every few seconds: each one sends up to
    MAX_TEXT_CHARS to the model."""
    import time
    now = time.monotonic()
    last = _last_request.get(username)
    if last is not None and now - last < COOLDOWN_SECONDS:
        raise SuggestError("Suggestions were just requested; try again in a few seconds", 429)
    _last_request[username] = now


def available(config: dict) -> bool:
    return bool((config.get("qda_mode") or {}).get("enabled")
                and _span_codebook_scheme(config) is not None
                and (config.get("ai_support") or {}).get("enabled")
                and _endpoint() is not None)


def _codes_with_definitions(config: dict, scheme: dict) -> List[Tuple[str, str]]:
    task_dir = config.get("task_dir", ".")
    project = config.get("annotation_task_name") or "default"
    names = [l.get("name") if isinstance(l, dict) else l for l in scheme.get("labels") or []]
    glosses: Dict[str, str] = {}
    try:
        from potato.codebook import blocks
        from potato.codebook.codebook import Codebook
        ids = Codebook.load(task_dir, project).label_to_id()
        by_id = blocks.gloss_by_code(task_dir, project)
        glosses = {name: by_id.get(code_id, "") for name, code_id in ids.items()}
    except Exception:  # noqa: BLE001 - names alone still work
        pass
    for label in scheme.get("labels") or []:
        if isinstance(label, dict) and not glosses.get(label.get("name")):
            glosses[label.get("name")] = label.get("description") or label.get("tooltip") or ""
    return [(n, " ".join(str(glosses.get(n) or "").split())) for n in names if n]


def build_prompt(codes: List[Tuple[str, str]], text: str) -> str:
    lines = [f"- {name}: {definition}" if definition else f"- {name}"
             for name, definition in codes]
    return (
        "You are helping a qualitative researcher code a passage with their codebook.\n\n"
        "CODEBOOK (use only these codes, spelled exactly):\n" + "\n".join(lines) + "\n\n"
        "TEXT:\n<<<\n" + text + "\n>>>\n\n"
        f"Propose at most {MAX_SUGGESTIONS} codings. For each, give the code, the exact "
        "passage it applies to copied character for character from the TEXT (a phrase or "
        "sentence, not the whole text), and one sentence on why the code's definition fits. "
        "Propose nothing when no code fits.\n\n"
        'Reply with JSON only: {"suggestions": [{"code": "...", "quote": "...", '
        '"reason": "..."}]}'
    )


def _occurrences(text: str, quote: str) -> List[Tuple[int, int]]:
    """Where ``quote`` occurs in ``text``, first match kind that finds any:
    exact, then ignoring case, then also allowing any run of whitespace
    (models normalise it). Matched on ``text`` itself, never on a lowered
    copy: a character whose lowercase is longer (İ) would shift every
    offset after it."""
    quote = (quote or "").strip()
    if not quote:
        return []
    patterns = [(re.escape(quote), 0), (re.escape(quote), re.IGNORECASE),
                (r"\s+".join(re.escape(p) for p in quote.split()), re.IGNORECASE)]
    for pattern, flags in patterns:
        found = [(m.start(), m.end()) for m in re.finditer(pattern, text, flags)]
        if found:
            return found
    return []


def _parse(reply: Any) -> List[dict]:
    if isinstance(reply, dict):
        data = reply
    else:
        text = str(reply or "")
        start = text.find("{")
        end = text.rfind("}")
        try:
            data = json.loads(text[start:end + 1]) if start >= 0 else {}
        except ValueError:
            data = {}
    items = data.get("suggestions") if isinstance(data, dict) else None
    return [i for i in (items or []) if isinstance(i, dict)][:MAX_SUGGESTIONS * 2]


def suggest(config: dict, *, instance_id: str, username: str) -> Dict[str, Any]:
    scheme = _span_codebook_scheme(config)
    if not (config.get("qda_mode") or {}).get("enabled") or scheme is None:
        raise SuggestError("Code suggestions need QDA Mode and a codebook-backed span scheme", 403)
    endpoint = _endpoint()
    if endpoint is None:
        raise SuggestError("Code suggestions need ai_support configured and reachable", 503)
    from potato.user_state_management import get_user_state_manager
    from potato.server_utils.item_access import item_problem
    state = get_user_state_manager().get_user_state(username)
    problem = item_problem(state, instance_id)
    if problem is not None:
        raise SuggestError(problem[0], problem[1])

    text = _ItemText(config).anchor(str(instance_id), None) or ""
    if not text.strip():
        raise SuggestError("This item has no text to code", 400)
    _cooldown(username)
    codes = _codes_with_definitions(config, scheme)
    # The model sees only this much, so quotes are looked for only here.
    shown = text[:MAX_TEXT_CHARS]
    prompt = build_prompt(codes, shown)
    try:
        reply = endpoint.query(prompt)
    except Exception as exc:  # noqa: BLE001 - surface, never crash the page
        logger.warning("code suggestion request failed: %s", exc)
        raise SuggestError("The AI endpoint did not answer; try again", 502)

    known = {name for name, _ in codes}
    try:
        existing = {(s.name, int(s.start), int(s.end))
                    for s in (state.get_span_annotations(str(instance_id)) or {})
                    if getattr(s, "schema", None) == scheme["name"]}
    except Exception:  # noqa: BLE001
        existing = set()
    out, seen = [], set()
    for item in _parse(reply):
        code = str(item.get("code") or "").strip()
        if code not in known:
            continue
        # A quote that occurs more than once goes to its first occurrence the
        # coder has not already coded with this code.
        where = next(((s, e) for s, e in _occurrences(shown, str(item.get("quote") or ""))
                      if (code, s, e) not in seen and (code, s, e) not in existing), None)
        if where is None:
            continue
        start, end = where
        seen.add((code, start, end))
        out.append({"code": f"{scheme['name']}::{code}", "name": code,
                    "start": start, "end": end, "text": text[start:end],
                    "before": text[max(0, start - 60):start], "after": text[end:end + 60],
                    "reason": str(item.get("reason") or "")[:300]})
        if len(out) >= MAX_SUGGESTIONS:
            break
    return {"instance_id": str(instance_id), "suggestions": out}


def accept(config: dict, *, instance_id: str, username: str, code: str,
           start: Any, end: Any) -> Dict[str, Any]:
    """Save one suggestion as the coder's span."""
    from .autocode import dispatch_save, resolve_code
    scheme, schema, name = resolve_code(config, code)
    if scheme.get("annotation_type") != "span":
        raise SuggestError("Only span codes are suggested")
    try:
        start, end = int(start), int(end)
    except (TypeError, ValueError):
        raise SuggestError("start and end must be character offsets")
    text = _ItemText(config).anchor(str(instance_id), None) or ""
    if not 0 <= start < end <= len(text):
        raise SuggestError("Those offsets are not in the item's text")
    status, body = dispatch_save(username, {
        "instance_id": str(instance_id), "annotations": {},
        "span_annotations": [{"schema": schema, "name": name, "title": name,
                              "start": start, "end": end, "target_field": "",
                              "value": text[start:end]}]})
    if status >= 400:
        raise SuggestError((body or {}).get("message") or (body or {}).get("error")
                           or "The save was refused", status)
    return {"saved": True, "code": code, "start": start, "end": end, "text": text[start:end]}
