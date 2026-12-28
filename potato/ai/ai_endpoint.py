
"""
Unified AI endpoint interface for various LLM providers.

A common interface for interacting with different LLM providers
including OpenAI, Anthropic, Hugging Face, Ollama, and VLLM endpoints.
"""

from dataclasses import dataclass, field
from enum import Enum
import importlib
import logging
from abc import ABC, abstractmethod
import os
import re
from typing import Dict, Any, Optional, List, Type, Union
import json
import threading
from string import Template

from pydantic import BaseModel

from .ai_prompt import get_ai_prompt

logger = logging.getLogger(__name__)


class Annotation_Type(Enum):
    RADIO = "radio"
    LIKERT = "likert"
    NUMBER = "number"
    TEXTBOX = "text"
    MULTISELECT = "multiselect"
    SPAN = "span"
    SELECT = "select"
    SLIDER = "slider"
    IMAGE_ANNOTATION = "image_annotation"
    VIDEO_ANNOTATION = "video_annotation"


@dataclass
class ImageData:
    """Data structure for image input to visual AI endpoints."""
    source: str  # 'url' | 'base64'
    data: str    # The URL or base64-encoded image data
    width: Optional[int] = None
    height: Optional[int] = None
    mime_type: Optional[str] = None  # e.g., 'image/jpeg', 'image/png'


@dataclass
class VisualAnnotationInput:
    """Input data structure for visual annotation AI assistance."""
    ai_assistant: str           # 'detection', 'classification', 'hint', 'pre_annotate', etc.
    annotation_type: str        # 'image_annotation' | 'video_annotation'
    task_type: str              # Specific task: 'detection', 'classification', 'scene_detection', etc.
    image_data: Union[ImageData, List[ImageData]]  # Single image or list of frames
    description: str            # Task description from annotation scheme
    labels: Optional[List[str]] = None  # Available labels for the task
    video_metadata: Optional[Dict[str, Any]] = field(default_factory=dict)  # fps, duration for video
    region: Optional[Dict[str, float]] = None  # Selected region for classification (x, y, width, height)
    confidence_threshold: float = 0.5  # Minimum confidence for detections


@dataclass
class AnnotationInput:
    ai_assistant: str
    annotation_type: Annotation_Type
    text: str
    description: str
    min_label: Optional[str] = ""
    max_label: Optional[str] = ""
    size: Optional[int] = -1
    labels: Optional[List[str]] = None
    min_value: Optional[int] = -1
    max_value: Optional[int] = -1
    step: Optional[int] = -1


#: Assistant types that exist only for video_annotation schemes (see
#: potato/ai/prompt/video_annotation.json). Each one is answered from frames
#: sampled out of the video.
VIDEO_ASSISTANTS = ("scene_detection", "keyframe_detection",
                    "tracking_suggestion", "frame_classification")


@dataclass
class ModelCapabilities:
    """
    Declares what operations an AI endpoint can perform.

    This dataclass is used to define the capabilities of different AI endpoints,
    enabling the system to automatically filter AI assistant buttons and validate
    requests based on what each model can actually do.

    Attributes:
        text_generation: Can generate text (hints, rationales, descriptions)
        vision_input: Can process images as input
        bounding_box_output: Can output precise coordinate detections
        text_classification: Can classify text into categories
        image_classification: Can classify images into categories
        rationale_generation: Can generate explanations/rationales for labels
        keyword_extraction: Can extract keywords from text (not applicable to images)
        mask_output: Can output pixel-level segmentation masks (RLE), not just boxes
        text_prompt_segmentation: Can segment from a text prompt ("the red car")
        interactive_segmentation: Can refine a mask from click/box prompts (SAM-class)
    """
    text_generation: bool = False
    vision_input: bool = False
    bounding_box_output: bool = False
    text_classification: bool = False
    image_classification: bool = False
    rationale_generation: bool = False
    keyword_extraction: bool = False
    # Segmentation is a genuinely different output shape from detection: a
    # detector that returns boxes cannot be asked for pixels, so the assistant
    # for it has to be gated separately or the button appears and then fails.
    mask_output: bool = False
    text_prompt_segmentation: bool = False
    interactive_segmentation: bool = False

    def supports_assistant(self, assistant_type: str, has_image_input: bool = False,
                           has_video_input: bool = False) -> bool:
        """
        Check if model supports a specific AI assistant type.

        Args:
            assistant_type: The type of AI assistant ('hint', 'keyword', 'rationale',
                          'detection', 'pre_annotate', 'classification', or one
                          of VIDEO_ASSISTANTS)
            has_image_input: Whether the current content is an image
            has_video_input: Whether the request is for a video_annotation
                scheme. The model is sent sampled frames, so this implies
                image input.

        Returns:
            True if the model supports this assistant type for the given input type
        """
        if assistant_type in VIDEO_ASSISTANTS:
            # The video assistants send sampled frames and ask for a JSON
            # answer (segments, keyframes, tracks, a label), so they need a
            # model that reads images and writes text. A detector such as
            # YOLO reads images but returns per-frame boxes, which none of
            # these result shapes can carry. They are video-only, so the
            # input flags do not change the answer.
            if assistant_type == "frame_classification":
                return (self.vision_input and self.text_generation
                        and self.image_classification)
            return self.vision_input and self.text_generation

        if has_video_input:
            # On a video, "Auto" asks for scene segments over the whole clip
            # (prompt/video_annotation.json, output video_scene_detection),
            # not boxes. Gating it on bounding_box_output, as for images,
            # refused it on every LLM vision endpoint, which are the only
            # endpoints that can produce segments.
            if assistant_type == "pre_annotate":
                return self.vision_input and self.text_generation
            # Everything else on a video is answered from frames.
            has_image_input = True

        if assistant_type == "hint":
            # Hints require text generation; for images, also need vision
            if has_image_input:
                return self.text_generation and self.vision_input
            return self.text_generation

        elif assistant_type == "keyword":
            # Keywords require keyword extraction AND text input (not images)
            # Keyword highlighting doesn't make sense for images
            return self.keyword_extraction and not has_image_input

        elif assistant_type == "rationale":
            # Rationales require rationale generation; for images, also need vision
            if has_image_input:
                return self.rationale_generation and self.vision_input
            return self.rationale_generation

        elif assistant_type in ("detection", "detect", "pre_annotate"):
            # Detection requires vision and bounding box output
            return self.bounding_box_output and self.vision_input

        elif assistant_type == "critique":
            # Critique reads an annotated crop and must say WHY it disagrees,
            # so it needs vision plus the ability to justify -- a detector that
            # only emits boxes has nothing to contribute. Deliberately not
            # gated on bounding_box_output: the model judges geometry it is
            # shown, it never has to produce any.
            return self.vision_input and self.rationale_generation

        elif assistant_type in ("segment", "segmentation"):
            # Segmentation needs pixel output, which detection capability does
            # NOT imply -- a box model asked for a mask returns nothing usable.
            return self.mask_output and self.vision_input

        elif assistant_type == "classification":
            # Classification depends on input type
            if has_image_input:
                return self.image_classification and self.vision_input
            return self.text_classification

        # Unknown assistant type - default to False for safety
        return False

    def get_supported_assistants(self, has_image_input: bool = False,
                                 has_video_input: bool = False) -> List[str]:
        """
        Get list of assistant types supported for the given input type.

        Args:
            has_image_input: Whether the current content is an image
            has_video_input: Whether the content is a video (adds the
                video-only assistant types to the candidates)

        Returns:
            List of supported assistant type names
        """
        all_types = ["hint", "keyword", "rationale", "detection", "pre_annotate",
                     "classification", "segment", "critique"]
        if has_video_input:
            all_types += list(VIDEO_ASSISTANTS)
        return [t for t in all_types
                if self.supports_assistant(t, has_image_input, has_video_input)]


class AIEndpointError(Exception):
    """Base exception for AI endpoint errors."""
    pass


class AIEndpointConfigError(AIEndpointError):
    """Exception raised for configuration errors."""
    pass


class AIEndpointRequestError(AIEndpointError):
    """Exception raised for request/API errors."""
    pass


#: Token usage reported by the most recent call made on this thread. Calls are
#: synchronous, so the call that just returned on a thread is the one that set
#: it, whichever endpoint instance made it.
_LAST_USAGE = threading.local()


_UNRESOLVED_ENV_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def without_unresolved_api_key(ai_config: Dict[str, Any]) -> Dict[str, Any]:
    """Drop an ``api_key`` that is still a ``${VAR}`` reference.

    Config loading leaves ``${VAR}`` as written when VAR is not set. The
    endpoints then read that text as a key (it is non-empty, so it also beat
    the provider's own environment fallback) and sent it with every request:
    no error at startup, and a 401 per AI call. Without it, each endpoint
    falls back to its environment variable or refuses to start with "API key
    is required", the same as a config that set no key. The agent runner and
    the coding-agent backends read ``api_key`` the same way and use this too.
    """
    key = ai_config.get("api_key") if isinstance(ai_config, dict) else None
    match = _UNRESOLVED_ENV_REFERENCE.search(key) if isinstance(key, str) else None
    if not match:
        return ai_config
    logger.error(
        f"ai_config.api_key refers to ${{{match.group(1)}}}, which is not set; "
        f"treating the key as missing. Set {match.group(1)} or remove api_key.")
    return {k: v for k, v in ai_config.items() if k != "api_key"}


class BaseAIEndpoint(ABC):
    """
    Abstract base class for AI endpoints.

    All AI endpoint implementations should inherit from this class
    and implement the required methods.
    """

    def _note_usage(self, input_tokens, output_tokens, cache_read_input_tokens=None,
                    cache_creation_input_tokens=None) -> None:
        """Record the token counts the provider reported for this call.

        The cache counts are the prompt tokens read from, or written to, the
        provider's prompt cache, when it reports them.

        Never raises: usage is bookkeeping, and a provider that changes its
        response shape must not turn a good answer into a failed call.
        """
        def count(v):
            return int(v) if v is not None else None
        try:
            _LAST_USAGE.value = {
                "input_tokens": count(input_tokens),
                "output_tokens": count(output_tokens),
            }
            if cache_read_input_tokens is not None or cache_creation_input_tokens is not None:
                _LAST_USAGE.value["cache_read_input_tokens"] = count(cache_read_input_tokens)
                _LAST_USAGE.value["cache_creation_input_tokens"] = count(
                    cache_creation_input_tokens)
        except (TypeError, ValueError):
            _LAST_USAGE.value = None

    def query_with_usage(self, prompt: str, output_format: Optional[Type[BaseModel]] = None,
                         prefix: str = ""):
        """``query()``, plus the provider's token counts when it reported them.

        Returns ``(reply, usage)``, where ``usage`` is ``{"input_tokens",
        "output_tokens"}`` or None for a provider that reports nothing. The
        labeling engine's call log records measured usage when there is some
        and marks the row estimated otherwise.
        """
        _LAST_USAGE.value = None
        _LAST_USAGE.truncated = False
        if prefix:
            reply = self.query_with_prefix(prefix, prompt, output_format)
        else:
            reply = self.query(prompt, output_format)
        usage = getattr(_LAST_USAGE, "value", None)
        if getattr(_LAST_USAGE, "truncated", False):
            usage = {**(usage or {}), "truncated": True}
        _LAST_USAGE.truncated = False
        _LAST_USAGE.value = None
        return reply, usage

    def query_with_prefix(self, prefix: str, prompt: str,
                          output_format: Optional[Type[BaseModel]] = None):
        """``query(prefix + prompt)``, with ``prefix`` marked as a reusable part.

        Callers that send many prompts starting with the same text (one judge
        question per rubric node over the same transcript) pass that text as
        the prefix. An endpoint whose provider caches prompt prefixes
        explicitly (Anthropic) overrides this; providers that cache
        automatically need only the shared text to come first, as it does here.
        """
        return self.query(prefix + prompt, output_format)

    def __init__(self, config: Dict[str, Any]):
        """
        Initialize the AI endpoint with configuration.

        Args:
            config: Configuration dictionary containing endpoint-specific settings
        """
        self.config = config
        self.description = config.get("description", "")
        self.annotation_type = config.get("annotation_type", "")
        self.ai_config = config.get("ai_config", {})
        self.ai_config = without_unresolved_api_key(self.ai_config)

        # Model configuration
        self.model = self.ai_config.get("model", self._get_default_model())
        # 800, not 100. 100 cannot complete any of the multi-label formats
        # this package ships: GeneralRationaleFormat over a three-label scheme
        # runs 300-500 tokens and GeneralKeywordFormat is similar, so the
        # generation was cut mid-object and parseStringToJson's salvage
        # ("extract complete key-value pairs") returned the inner fragment --
        # a plausible-looking dict of the wrong type. The tooltip read "No
        # rationales available" and nothing anywhere said the reply had been
        # truncated. Every bundled example that uses this sets max_tokens;
        # nothing warned the author who did not.
        #
        # A cap costs nothing unless the model reaches it, so raising it does
        # not make short answers longer.
        self.max_tokens = self.ai_config.get("max_tokens", 800)
        self.temperature = self.ai_config.get("temperature", 0.1)

        # prompt
        self.prompts = get_ai_prompt()

        # Initialize the client
        self._initialize_client()

    @abstractmethod
    def _initialize_client(self) -> None:
        """Initialize the client for the specific AI provider."""
        pass

    @abstractmethod
    def _get_default_model(self) -> str:
        """Get the default model name for this provider."""
        pass

    @abstractmethod
    def query(self, prompt: str, output_format: Optional[Type[BaseModel]] = None):
        """
        Send a query to the AI model and return the response.

        Every endpoint takes the same two arguments. Callers pass a pydantic
        model when they want JSON back and omit it (or pass None) for free
        text, and the same call has to work whichever provider is configured.
        Endpoints used to disagree: Anthropic's took only the prompt and the
        others required the schema, so each provider broke a different set of
        features with a TypeError that callers caught and logged.

        Args:
            prompt: The prompt to send to the model
            output_format: Pydantic model the reply should match, or None

        Returns:
            The model's response as a string

        Raises:
            AIEndpointRequestError: If the request fails
        """
        pass

    def chat_query_with_image(
        self,
        messages: List[Dict[str, Any]],
        images: Optional[List["ImageData"]] = None,
    ) -> str:
        """
        Send a multi-turn chat with interleaved images to the AI model.

        Messages may contain content blocks (text + image) instead of plain strings.
        Used by the live agent runner for vision-based agent loops.

        Default implementation raises NotImplementedError — only vision-capable
        endpoints should override this.

        Args:
            messages: List of message dicts. 'content' may be a string or a list
                      of content blocks (e.g., {"type": "text", "text": "..."} or
                      {"type": "image", "source": {...}}).
            images: Optional list of ImageData to include (alternative to inline images).

        Returns:
            The model's response as a plain text string.

        Raises:
            NotImplementedError: If the endpoint doesn't support vision.
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support chat_query_with_image. "
            f"Use a vision-capable endpoint (e.g., anthropic_vision)."
        )

    def chat_query(self, messages: List[Dict[str, str]]) -> str:
        """
        Send a multi-turn chat conversation to the AI model.

        Default implementation flattens messages into a single prompt and calls query().
        Subclasses should override with native multi-turn support.

        Args:
            messages: List of message dicts with 'role' and 'content' keys.
                      Roles: 'system', 'user', 'assistant'

        Returns:
            The model's response as a plain text string.
        """
        # Flatten messages into a single prompt
        parts = []
        for msg in messages:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if role == "system":
                parts.append(f"System: {content}")
            elif role == "assistant":
                parts.append(f"Assistant: {content}")
            else:
                parts.append(f"User: {content}")
        prompt = "\n\n".join(parts) + "\n\nAssistant:"

        try:
            result = self.query(prompt)
            # query() may return parsed JSON or a string; ensure we return a string
            if isinstance(result, dict):
                return result.get("response", result.get("content", str(result)))
            return str(result)
        except Exception as e:
            raise AIEndpointRequestError(f"Chat query failed: {e}")

    #: Every spelling a provider uses for "I stopped because I ran out of
    #: budget". Compared case-insensitively against the last dotted segment, so
    #: a Gemini `FinishReason.MAX_TOKENS` enum matches as readily as OpenAI's
    #: bare `"length"`. Checking only `"length"` meant Anthropic, Gemini and
    #: Ollama could truncate a reply in total silence.
    TRUNCATION_REASONS = frozenset({
        "length",            # openai, vllm, openrouter, huggingface, ollama
        "max_tokens",        # anthropic
        "maxtokens",         # anthropic, defensive
        "max_output_tokens",  # gemini, older SDKs
        "model_length",      # vllm, when the context rather than max_tokens ran out
    })

    @classmethod
    def _is_truncation_reason(cls, finish_reason) -> bool:
        """Whether a provider's stop reason means "ran out of budget".

        Accepts a string, an enum, or None. Enums are compared by their last
        dotted segment because `str(FinishReason.MAX_TOKENS)` renders as
        `"FinishReason.MAX_TOKENS"` on some SDK versions and `"MAX_TOKENS"` on
        others, and the caller should not have to know which.
        """
        if finish_reason is None:
            return False
        token = getattr(finish_reason, "name", None) or str(finish_reason)
        return token.rsplit(".", 1)[-1].strip().lower() in cls.TRUNCATION_REASONS

    @staticmethod
    def _stop_reason(response, *names):
        """Read the first of ``names`` off a response that may be dict or object.

        The Ollama client returns something that answers to both, and Gemini
        buries its reason one level down on ``candidates[0]``. Callers should
        not have to branch on that to ask a yes/no question.
        """
        for name in names:
            if hasattr(response, "get"):
                try:
                    value = response.get(name)
                except Exception:  # pragma: no cover - exotic mapping
                    value = None
            else:
                value = None
            if value is None:
                value = getattr(response, name, None)
            if value is not None:
                return value
        return None

    def _warn_if_truncated(self, finish_reason, where="response"):
        """
        Say so when the model ran out of budget mid-answer.

        Truncation and unconstrained output produce the same symptom -- a dict
        the renderer cannot read and a tooltip saying the assistant has nothing
        -- because `parseStringToJson`'s salvage step happily returns the
        complete key-value pairs it found inside a cut-off object. Separating
        the two took a live server and a run at each max_tokens value; the
        finish reason was in the response all along.

        Args:
            finish_reason: The API's stop/finish reason for the choice. May be a
                string, an enum, or None; `None` is treated as "not truncated",
                since a provider that reports nothing is not evidence either way.
            where: What was being generated, for the message
        """
        # Kept for callers that must not use a cut-off reply at all (a Solo
        # prompt draft): the salvage step turns one into a plausible dict.
        self.last_truncated = self._is_truncation_reason(finish_reason)
        # Also per thread, for query_with_usage: an endpoint object can be
        # shared by threads, and its attribute then names another call.
        _LAST_USAGE.truncated = bool(self.last_truncated)
        if not self.last_truncated:
            return
        logger.warning(
            "The model hit max_tokens (%s) before finishing this %s, so the "
            "reply is cut off and may parse into the wrong shape. Raise "
            "ai_config.max_tokens.", self.max_tokens, where)

    @staticmethod
    def parseStringToJson(response_content: str) -> str:
        """
        Parse structured output from any LLM response, with robust fallbacks.

        Handles common issues across all endpoint types (ollama, vllm, openai, etc.):
        1. Clean JSON responses -> direct parse
        2. JSON wrapped in markdown code blocks (```json ... ```)
        3. JSON embedded in surrounding prose text
        4. Truncated JSON (max_tokens exceeded) -> extract complete key-value pairs
        5. Plain text with no JSON structure -> return as {"response": text}

        Args:
            response_content: Raw response string from the LLM

        Returns:
            Parsed dict or the raw string if JSON extraction succeeds

        Raises:
            ValueError: Only if response is completely empty
        """
        import re

        # Handle empty or None content
        if not response_content:
            raise ValueError("Empty response content received from AI endpoint")

        # If it's already a dict, return it
        if isinstance(response_content, dict):
            return response_content

        # Convert to string if needed
        content_str = str(response_content).strip()
        if not content_str:
            raise ValueError("Empty response content received from AI endpoint")

        # A reply that is JSON as it stands is the answer, even when a string
        # in it mentions a <think> tag (a judge quoting an agent trace).
        try:
            return json.loads(content_str)
        except json.JSONDecodeError:
            pass

        # Strategy 0: Strip thinking/reasoning blocks that wrap the actual output
        # Many models (qwen3, deepseek, etc.) produce <think>...</think> blocks.
        # Blocks of one tag go first, so a <thought> quoted inside a <think>
        # does not end it; then any tag closes any other, for a reply such as
        # <thinking>...</think>.
        tags = r'(?:think|thinking|thought|inner_monologue)'
        cleaned = content_str
        for tag in ['think', 'thinking', 'thought', 'inner_monologue']:
            cleaned = re.sub(rf'<{tag}>[\s\S]*?</{tag}>\s*', '', cleaned,
                             flags=re.IGNORECASE)
        cleaned = re.sub(rf'<{tags}>[\s\S]*?</{tags}>\s*', '', cleaned,
                         flags=re.IGNORECASE).strip()
        opened = re.search(rf'<{tags}>', cleaned, flags=re.IGNORECASE)
        if opened and opened.start() == 0:
            # The reply is a block that never closes: it ran out of tokens
            # before the answer, and JSON inside it is a draft.
            return {"response": ""}
        if opened:
            # An answer followed by a block that never closes.
            try:
                return json.loads(cleaned[:opened.start()].strip())
            except json.JSONDecodeError:
                pass
        if cleaned != content_str:
            if not cleaned:
                # Nothing but reasoning: there is no answer to parse.
                return {"response": ""}
            content_str = cleaned

        # Strategy 1: Try direct JSON parse
        try:
            return json.loads(content_str)
        except json.JSONDecodeError:
            pass

        # Strategy 2: Extract from markdown code blocks
        for pattern in [
            r'```json\s*([\s\S]*?)\s*```',
            r'```\s*([\s\S]*?)\s*```',
        ]:
            match = re.search(pattern, content_str)
            if match:
                try:
                    return json.loads(match.group(1).strip())
                except json.JSONDecodeError:
                    pass

        # Strategy 3: Extract from tool call format
        # Some models return: <tool_call>{"name": "...", "arguments": {...}}</tool_call>
        # or function_call blocks
        for pattern in [
            r'<tool_call>\s*([\s\S]*?)\s*</tool_call>',
            r'<function_call>\s*([\s\S]*?)\s*</function_call>',
            r'<output>\s*([\s\S]*?)\s*</output>',
            r'<result>\s*([\s\S]*?)\s*</result>',
            r'<answer>\s*([\s\S]*?)\s*</answer>',
        ]:
            match = re.search(pattern, content_str, re.IGNORECASE)
            if match:
                try:
                    parsed = json.loads(match.group(1).strip())
                    # If it's a tool call wrapper, extract the arguments
                    if isinstance(parsed, dict) and 'arguments' in parsed:
                        return parsed['arguments']
                    return parsed
                except json.JSONDecodeError:
                    pass

        # Strategy 4: Find a JSON object anywhere in the text
        # Greedy match for the outermost { ... }
        match = re.search(r'\{[\s\S]*\}', content_str)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError:
                pass

        # Strategy 4: Salvage truncated JSON
        # Extract complete "key": "value" and "key": number pairs
        salvaged = BaseAIEndpoint._salvage_key_value_pairs(content_str)
        if salvaged:
            logger.warning(
                f"Salvaged {len(salvaged)} fields from truncated/malformed response"
            )
            return salvaged

        # Strategy 6: Parse XML-style output
        # Some models (especially larger ones) produce XML like:
        # <label>joy</label><confidence>90</confidence>
        # or <response><label>joy</label></response>
        xml_result = BaseAIEndpoint._parse_xml_to_dict(content_str)
        if xml_result:
            logger.info(
                f"Parsed {len(xml_result)} fields from XML-style response"
            )
            return xml_result

        # Strategy 7: Return raw text wrapped in a dict
        logger.warning(
            f"Could not parse JSON or XML from response ({len(content_str)} chars), "
            f"returning as raw text"
        )
        return {"response": content_str}

    @staticmethod
    def _salvage_key_value_pairs(text: str) -> Optional[dict]:
        """Extract key-value pairs from truncated or malformed JSON.

        Handles cases where max_tokens cuts off a response mid-field, e.g.:
        {"label": "joy", "confidence": 90, "reasoning": "The text expres...

        Returns:
            Dict of extracted key-value pairs, or None if nothing found.
        """
        import re
        result = {}

        # Extract "key": "value" pairs (string values)
        for match in re.finditer(r'"(\w+)"\s*:\s*"([^"]*)"', text):
            result[match.group(1)] = match.group(2)

        # Extract "key": number pairs
        for match in re.finditer(r'"(\w+)"\s*:\s*(-?\d+(?:\.\d+)?)\b', text):
            key = match.group(1)
            if key not in result:
                try:
                    val = float(match.group(2))
                    result[key] = int(val) if val == int(val) else val
                except ValueError:
                    pass

        # Extract "key": true/false/null
        for match in re.finditer(r'"(\w+)"\s*:\s*(true|false|null)\b', text):
            key = match.group(1)
            if key not in result:
                val_str = match.group(2)
                result[key] = (
                    True if val_str == 'true'
                    else False if val_str == 'false'
                    else None
                )

        return result if result else None

    @staticmethod
    def _parse_xml_to_dict(text: str) -> Optional[dict]:
        """Extract key-value pairs from XML-style LLM output.

        Handles patterns like:
        - <label>joy</label><confidence>90</confidence>
        - <response><label>joy</label></response>
        - Mixed XML with text: "The emotion is <label>joy</label>"

        Returns:
            Dict of tag->content pairs, or None if no XML tags found.
        """
        import re
        result = {}

        # Find all <tag>content</tag> pairs (non-nested simple tags)
        for match in re.finditer(
            r'<(\w+)>([^<]*)</\1>', text, re.IGNORECASE
        ):
            tag = match.group(1).lower()
            value = match.group(2).strip()

            # Skip wrapper tags that contain other tags
            if tag in ('response', 'output', 'result', 'answer', 'root'):
                continue

            # Try to parse numeric values
            try:
                if '.' in value:
                    result[tag] = float(value)
                else:
                    result[tag] = int(value)
            except ValueError:
                # Boolean
                if value.lower() in ('true', 'false'):
                    result[tag] = value.lower() == 'true'
                else:
                    result[tag] = value

        return result if result else None

    def _as_structured(self, result, output_format):
        """
        One return type for the AI-help path, whatever the endpoint returned.

        `query()` is not consistent across endpoints and never has been: ollama,
        vllm and openrouter return `parseStringToJson(...)` -- a dict -- while
        openai, huggingface, anthropic and gemini return
        `response.choices[0].message.content`, a string. `/get_ai_suggestion`
        reads that difference as success versus failure:

            if isinstance(res, dict):  return jsonify(res)
            elif isinstance(res, str): return jsonify({"error": res})

        So the endpoint that gets structured output *right* -- openai sends
        `response_format: json_schema`, which local vLLM servers honour -- had
        its correct answer delivered to the browser labelled as an error, and
        the annotator read "No hint available" over a complete hint.

        Only converted when a schema was actually requested. Without one the
        caller asked for free text (the model arena, chat) and a string is the
        answer. A string that will not parse is left alone: `get_ai` also
        returns "Unable to generate suggestion - ..." messages, and those really
        are errors.
        """
        if not isinstance(result, str):
            return result
        if output_format is None or not hasattr(output_format, "model_json_schema"):
            return result
        try:
            parsed = self.parseStringToJson(result)
        except Exception:
            return result
        if not isinstance(parsed, dict):
            return result
        # `parseStringToJson` never fails: text it cannot read comes back as
        # {"response": "<the text>"}. Accept the parse only when it produced at
        # least one key the schema asked for, so an error message -- "Unable to
        # generate suggestion - prompt not configured" -- stays a string the
        # route can report instead of being handed to the tooltip as data.
        try:
            wanted = set(output_format.model_json_schema().get("properties", {}))
        except Exception:
            wanted = set()
        if wanted and not (wanted & set(parsed)):
            return result
        return parsed

    def get_ai(self, data: AnnotationInput, output_format) -> str:
        """
        Get a hint for annotating the given text.

        Args:
            text: The text to get a hint for

        Returns:
            A helpful hint for annotation
        """
        
        try:
            # Check if annotation type exists (comparing string against enum values)
            valid_types = [e.value for e in Annotation_Type]
            if data.annotation_type not in valid_types:
                logger.warning(f"Annotation type '{data.annotation_type}' not found")
                return "Unable to generate suggestion - annotation type not configured"
                    
            # Check if ai_assistant exists
            ai_prompt = get_ai_prompt()
            if data.ai_assistant not in ai_prompt[data.annotation_type]:
                logger.warning(f"'ai_assistant' not found for {data.annotation_type}")
                return "Unable to generate suggestion - prompt not configured"
            
            template_str = self.prompts.get(data.annotation_type).get(data.ai_assistant).get("prompt")
            template = Template(template_str)
            prompt = template.substitute(
                text=data.text,
                description=data.description,
                min_label=data.min_label,
                max_label=data.max_label,
                size=data.size,
                labels=data.labels,
                min_value=data.min_value,
                max_value=data.max_value,  
                step=data.step             
            )
            result = self.query(prompt, output_format)
            return self._as_structured(result, output_format)
        except Exception as e:
            logger.error(f"[get_ai] AnnotationInput: {data}")
            logger.error(f"[get_ai] Error for {data.annotation_type}/{data.ai_assistant}: {type(e).__name__}: {e}")
            import traceback
            logger.error(f"[get_ai] Traceback:\n{traceback.format_exc()}")
            return "Unable to generate hint at this time."

    def health_check(self) -> bool:
        """
        Check if the AI endpoint is healthy and accessible.

        Returns:
            True if the endpoint is healthy, False otherwise
        """
        try:
            # Simple test query
            test_response = self.query("Hello")
            return bool(test_response and test_response.strip())
        except Exception as e:
            logger.error(f"Health check failed: {e}")
            return False


class AIEndpointFactory:
    """
    Factory class for creating AI endpoint instances.

    Endpoint classes whose modules pull in optional SDKs (ollama, openai,
    anthropic, google-genai, huggingface_hub, ...) are registered lazily as
    (module, class name) specs and only imported when a config actually
    selects that endpoint_type. A core install must be able to import this
    module — and boot the server — without any of those SDKs present.
    """

    _endpoints = { }
    # endpoint_type -> (relative module name, class name), resolved on demand
    _lazy_endpoints = { }
    # endpoint_type -> pip requirement to suggest when the import fails
    _install_hints = { }

    @classmethod
    def register_endpoint(cls, endpoint_type: str, endpoint_class: type):
        """Register a new endpoint type."""
        cls._endpoints[endpoint_type] = endpoint_class

    @classmethod
    def register_lazy_endpoint(cls, endpoint_type: str, module_name: str,
                               class_name: str, install_hint: str = None):
        """Register an endpoint type without importing its module yet."""
        cls._lazy_endpoints[endpoint_type] = (module_name, class_name)
        if install_hint:
            cls._install_hints[endpoint_type] = install_hint

    @classmethod
    def has_endpoint(cls, endpoint_type: str) -> bool:
        """Whether an endpoint type is registered (its SDK may still be missing)."""
        return endpoint_type in cls._endpoints or endpoint_type in cls._lazy_endpoints

    @classmethod
    def _resolve_endpoint_class(cls, endpoint_type: str) -> type:
        """Return the class for an endpoint type, importing its module on first use.

        Raises AIEndpointConfigError if the endpoint's optional dependency is
        not installed.
        """
        if endpoint_type in cls._endpoints:
            return cls._endpoints[endpoint_type]
        module_name, class_name = cls._lazy_endpoints[endpoint_type]
        try:
            module = importlib.import_module(module_name, package=__package__)
        except ImportError as e:
            hint = cls._install_hints.get(endpoint_type)
            hint_msg = f" Install it with: pip install {hint}" if hint else ""
            raise AIEndpointConfigError(
                f"The '{endpoint_type}' endpoint requires an optional dependency "
                f"that is not installed ({e}).{hint_msg}"
            )
        endpoint_class = getattr(module, class_name)
        cls._endpoints[endpoint_type] = endpoint_class
        return endpoint_class

    @classmethod
    def endpoint_class_for(cls, endpoint_type: Optional[str]) -> Optional[type]:
        """The class registered as ``endpoint_type``, or None.

        None for an unknown type or one whose optional dependency is missing.
        Builds nothing, so it is safe before the AI cache manager exists.
        """
        if not endpoint_type or not cls.has_endpoint(endpoint_type):
            return None
        try:
            return cls._resolve_endpoint_class(endpoint_type)
        except Exception as e:  # noqa: BLE001
            logger.debug("Cannot resolve endpoint class %r: %s", endpoint_type, e)
            return None

    @classmethod
    def create_endpoint(cls, config: Dict[str, Any]) -> Optional[BaseAIEndpoint]:
        """
        Create an AI endpoint instance based on configuration.

        Args:
            config: Configuration dictionary containing ai_support settings

        Returns:
            An AI endpoint instance or None if AI support is disabled

        Raises:
            AIEndpointConfigError: If the configuration is invalid
        """
        if not config.get("ai_support", {}).get("enabled", False):
            return None

        ai_support = config["ai_support"]
        endpoint_type = ai_support.get("endpoint_type")

        if not endpoint_type:
            raise AIEndpointConfigError("endpoint_type is required when ai_support is enabled")

        if not cls.has_endpoint(endpoint_type):
            raise AIEndpointConfigError(f"Unknown endpoint type: {endpoint_type}")

        # May raise AIEndpointConfigError with an install hint if the
        # endpoint's optional SDK is not installed.
        endpoint_class = cls._resolve_endpoint_class(endpoint_type)

        # Prepare endpoint configuration
        endpoint_config = {
            "ai_config": ai_support.get("ai_config", {})
        }

        try:
            return endpoint_class(endpoint_config)
        except Exception as e:
            raise AIEndpointConfigError(f"Failed to create {endpoint_type} endpoint: {e}")


# Legacy function for backward compatibility
def get_ai_endpoint(config: dict):
    """
    Get an AI endpoint instance (legacy function).

    This function is maintained for backward compatibility.
    New code should use AIEndpointFactory.create_endpoint().
    """
    return AIEndpointFactory.create_endpoint(config)


# Register built-in endpoints lazily: nothing here imports an SDK. The
# endpoint module (and the optional package it wraps) is imported the first
# time a config selects that endpoint_type. A hint names the extra where one
# exists, so pip applies the version floors setup.py declares; it is printed
# after "pip install " as is, so an extra carries its own shell quotes.
for _type, _module, _class, _hint in [
    ("ollama", ".ollama_endpoint", "OllamaEndpoint", "'potato-annotation[ai]'"),
    ("openai", ".openai_endpoint", "OpenAIEndpoint", "'potato-annotation[ai]'"),
    ("huggingface", ".huggingface_endpoint", "HuggingfaceEndpoint",
     "'potato-annotation[huggingface]'"),
    ("gemini", ".gemini_endpoint", "GeminiEndpoint", "'potato-annotation[ai]'"),
    ("anthropic", ".anthropic_endpoint", "AnthropicEndpoint", "'potato-annotation[ai]'"),
    ("vllm", ".vllm_endpoint", "VLLMEndpoint", None),
    ("yolo", ".yolo_endpoint", "YOLOEndpoint", "ultralytics"),
    ("ollama_vision", ".ollama_vision_endpoint", "OllamaVisionEndpoint", "'potato-annotation[ai]'"),
    ("openai_vision", ".openai_vision_endpoint", "OpenAIVisionEndpoint", "'potato-annotation[ai]'"),
    ("anthropic_vision", ".anthropic_vision_endpoint", "AnthropicVisionEndpoint",
     "'potato-annotation[ai]'"),
    ("openrouter", ".openrouter_endpoint", "OpenRouterEndpoint", None),
    # Optional GPU segmentation. Lazy on purpose: a module-level torch
    # import loads the whole ML stack at boot for every user who happens
    # to have torch installed, whether or not they use segmentation.
    ("sam", ".sam_endpoint", "SAMEndpoint", "'potato-annotation[vision]'"),
    # Text-prompt segmentation, server-side. Weights are user-supplied and
    # licence-gated; nothing is bundled or downloaded. See sam3_endpoint.py.
    ("sam3", ".sam3_endpoint", "SAM3Endpoint", "onnxruntime"),
    # Alias kept for configs written against the old AICacheManager name.
    ("open_router", ".openrouter_endpoint", "OpenRouterEndpoint", None),
    # Decision ("System One") models: probabilities over options, no text.
    # systemone is plain HTTP (Jev, OpenJev, laya-serve); laya runs in
    # process and imports torch only when a model is first loaded.
    ("systemone", ".systemone_endpoint", "SystemOneEndpoint", None),
    ("laya", ".laya_endpoint", "LayaEndpoint", "'potato-annotation[decision]'"),
]:
    AIEndpointFactory.register_lazy_endpoint(_type, _module, _class, _hint)
del _type, _module, _class, _hint


def visual_endpoint_capabilities(config: Optional[Dict[str, Any]]) -> Optional[ModelCapabilities]:
    """The CAPABILITIES of the endpoint class that will answer image and video
    requests, read from ``config`` without building an endpoint.

    Follows the choice ``AICacheManager._configured_visual_endpoint`` makes at
    runtime: ``ai_support.visual_endpoint_type`` when it is set and differs
    from ``endpoint_type``, otherwise ``endpoint_type`` if that class takes
    images. Schema generators call this because the page template is built
    before the AI cache manager exists.

    Returns None when the answer is not known from config alone: no global
    ``ai_support``, an unknown or uninstalled endpoint type, a class with no
    CAPABILITIES, or a main endpoint that does not take images (the runtime
    then probes for a visual endpoint on the first request).
    """
    ai_support = (config or {}).get("ai_support") or {}
    if not isinstance(ai_support, dict) or not ai_support.get("enabled"):
        return None
    main_type = ai_support.get("endpoint_type")
    visual_type = ai_support.get("visual_endpoint_type")

    if visual_type and visual_type != main_type:
        visual_class = AIEndpointFactory.endpoint_class_for(visual_type)
        if visual_class is not None:
            caps = getattr(visual_class, "CAPABILITIES", None)
            return caps if isinstance(caps, ModelCapabilities) else None

    main_class = AIEndpointFactory.endpoint_class_for(main_type)
    if main_class is None or not hasattr(main_class, "query_with_image"):
        return None
    caps = getattr(main_class, "CAPABILITIES", None)
    return caps if isinstance(caps, ModelCapabilities) else None


def parse_llm_json(response_content):
    """Parse a model reply into a dict: fences, prose, <think> blocks, XML."""
    return BaseAIEndpoint.parseStringToJson(response_content)


def json_schema_instruction(output_format) -> str:
    """Prompt suffix asking for JSON that matches ``output_format``.

    For providers without a constrained-decoding parameter. Empty when there
    is no schema, so free-text calls are left as they are.
    """
    if output_format is None or not hasattr(output_format, "model_json_schema"):
        return ""
    try:
        schema = json.dumps(output_format.model_json_schema())
    except Exception:  # noqa: BLE001
        return ""
    return ("\n\nRespond with only a JSON object matching this JSON schema, "
            "with no other text:\n" + schema)


def normalize_confidence(raw, default: float = 0.5) -> float:
    """A model's confidence as a probability in [0, 1].

    The prompt asks for 0-100, but models also answer on the 0-1 scale.
    Dividing every reply by 100 read ``0.92`` as 0.0092, so every such item
    looked like the least certain one in the pool. A value in [0, 1] is taken
    as a probability, one in (1, 100] as a percentage, and anything else is
    clamped.
    """
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if value != value:  # NaN
        return default
    if value <= 0:
        return 0.0
    if value <= 1:
        return value
    if value <= 100:
        return value / 100.0
    return 1.0
