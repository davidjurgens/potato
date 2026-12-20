"""
What each Claude model accepts, for the call sites that build Messages
requests by hand.

Two things changed after Claude Sonnet 4.6 / Opus 4.6 that the old call
sites did not survive:

* Sampling parameters. Opus 4.7 and later, Sonnet 5 and later, Haiku 5.5,
  and the Fable and Mythos families return HTTP 400 for ``temperature``
  (Sonnet 5.5 and Haiku 5.5 for any non-default value). Every Anthropic
  call in potato sent one, so pointing a study at a current model failed
  on the first request.
* Thinking on by default. Those models run adaptive thinking when the
  request does not mention it, so ``response.content[0]`` can be a
  ``thinking`` block, which has no ``.text``. When thinking uses up
  max_tokens, or the model declines (``stop_reason: "refusal"``, an HTTP
  200), there is no text at all, and the caller's JSON parse used to fail
  with an error that named neither cause.
"""

import functools
import inspect
import logging
import re
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

# The Sonnet the agent runner, the coding-agent backend and the vision
# endpoint default to. It needs an exact row in potato.ai.cost.PRICE_TABLE
# so that cap_usd binds for a study that never names a model.
DEFAULT_SONNET_MODEL = "claude-sonnet-5-5"

# Models that still take temperature: Claude 3.x and the 4.x line up to
# 4.6 (Sonnet 4 / 4.5 / 4.6, Opus 4 / 4.1 / 4.5 / 4.6, Haiku 4.5), with an
# optional date suffix. Any other claude-* name is a newer model, and every
# model released after 4.6 rejects sampling parameters, so unknown Claude
# names default to omitting them.
_SAMPLING_OK = re.compile(
    r"claude-(?:"
    r"3(?:-\d+)?-(?:opus|sonnet|haiku)"            # claude-3-5-sonnet
    r"|(?:opus|sonnet|haiku)-3(?:-\d+)?"           # claude-haiku-3-5
    r"|(?:opus|sonnet|haiku)-4(?:-[0-6])?"         # claude-sonnet-4-6
    r"|instant(?:-\d+)?|2(?:\.\d+)?"
    r")(?:-latest)?(?:[-@]\d{8})?(?:-v\d+(?::\d+)?)?"
)

_warned_models = set()


class AnthropicReplyError(RuntimeError):
    """A Messages reply with no text, and the stop_reason that explains it."""


def _bare_model_id(model: str) -> str:
    """Strip provider prefixes: ``anthropic.``, ``us.anthropic.``,
    ``anthropic/`` (OpenRouter)."""
    name = (model or "").strip().lower()
    name = name.rsplit("/", 1)[-1]
    if "anthropic." in name:
        name = name.split("anthropic.", 1)[1]
    return name


def accepts_sampling_params(model: str) -> bool:
    """True if ``model`` accepts ``temperature`` / ``top_p`` / ``top_k``.

    A name that is not a Claude model (a proxy alias, a local server's
    served-model id) is assumed to accept them, which is what the call
    sites did before.
    """
    name = _bare_model_id(model)
    if not name.startswith("claude-"):
        return True
    return _SAMPLING_OK.fullmatch(name) is not None


@functools.lru_cache(maxsize=1)
def _sdk_takes_temperature() -> bool:
    """True if the installed SDK's ``messages.create`` has a ``temperature``
    parameter. anthropic 0.x does; 1.x and later dropped it from the
    signature and raise TypeError on it, though the API still accepts the
    field for the models that take it."""
    try:
        from anthropic.resources.messages import Messages
        return "temperature" in inspect.signature(Messages.create).parameters
    except Exception:  # noqa: BLE001 - no SDK, or a layout we don't know
        return True


def sampling_kwargs(model: str, temperature: Optional[float],
                    explicit: bool = False) -> Dict[str, Any]:
    """The ``temperature`` kwarg for a Messages request, or nothing.

    On an SDK whose ``create`` no longer takes ``temperature`` the value
    goes in ``extra_body``, which the SDK merges into the request JSON, so
    the request is the same on either SDK line. No call site passes its
    own ``extra_body``.

    ``explicit`` says the study config set temperature itself. Dropping a
    value the researcher chose is logged once per model, so a run on a
    current model does not silently ignore part of the config.
    """
    if temperature is None:
        return {}
    if accepts_sampling_params(model):
        if _sdk_takes_temperature():
            return {"temperature": temperature}
        return {"extra_body": {"temperature": temperature}}
    if explicit and model not in _warned_models:
        _warned_models.add(model)
        logger.warning(
            "%s does not accept temperature; ignoring temperature=%s "
            "from ai_config.", model, temperature)
    return {}


def _is_claude(model: str) -> bool:
    return _bare_model_id(model).startswith("claude-")


def effort_kwargs(model: str, effort: str = "low") -> Dict[str, Any]:
    """``output_config.effort`` for models that think by default, else nothing.

    Used on the short JSON labelling calls, so thinking does not spend the
    whole max_tokens budget. Sonnet 4.5 and Haiku 4.5 reject ``effort``;
    they take sampling parameters, so this gate leaves them out.
    """
    if _is_claude(model) and not accepts_sampling_params(model):
        return {"output_config": {"effort": effort}}
    return {}


def thinking_kwargs(model: str) -> Dict[str, Any]:
    """Ask for summarized thinking on models that think by default.

    Their default display is "omitted": thinking blocks, including the
    notes between tool calls, come back with empty text. The coding-agent
    trace shows that reasoning to annotators, so it has to be requested.
    """
    if _is_claude(model) and not accepts_sampling_params(model):
        return {"thinking": {"type": "adaptive", "display": "summarized"}}
    return {}


def _field(obj: Any, name: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(name)
    value = getattr(obj, name, None)
    if value is None:
        extra = getattr(obj, "model_extra", None) or {}
        value = extra.get(name)
    return value


def refusal_category(response: Any) -> Optional[str]:
    """``stop_details.category`` of a refused reply, or None."""
    details = _field(response, "stop_details")
    return _field(details, "category") if details is not None else None


def response_text(response: Any) -> str:
    """Concatenated text of a Messages response's ``text`` blocks.

    Skips ``thinking`` and ``tool_use`` blocks. A block with no ``type`` but
    a ``text`` is read as text. A reply with no text raises
    AnthropicReplyError when stop_reason is "refusal" or "max_tokens";
    otherwise it returns "".
    """
    parts = []
    for block in getattr(response, "content", None) or []:
        if isinstance(block, dict):
            btype, text = block.get("type"), block.get("text")
        else:
            btype, text = getattr(block, "type", None), getattr(block, "text", None)
        if btype == "text" or (btype is None and isinstance(text, str)):
            parts.append(text or "")
    text = "".join(parts)
    if not text:
        stop = _field(response, "stop_reason")
        if stop == "refusal":
            raise AnthropicReplyError(
                "the model declined the request (stop_reason=refusal, "
                f"category={refusal_category(response)})")
        if stop == "max_tokens":
            raise AnthropicReplyError(
                "the reply ran out of max_tokens before any text, most likely "
                "while thinking; raise max_tokens or lower effort")
    return text
